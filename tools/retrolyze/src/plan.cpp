#include "replay.hpp"

#include <algorithm>
#include <array>
#include <charconv>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <iomanip>
#include <iterator>
#include <limits>
#include <map>
#include <optional>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <system_error>
#include <tuple>
#include <utility>
#include <vector>

namespace rc {
namespace {
// All intervals use [start, end) on the demo's 64 Hz clock. Server ticks are
// additional metadata and never used for seeking or pairing video frames.
using Tick = std::int64_t;
using Id = std::uint64_t;
using Span = std::pair<Tick, Tick>;
constexpr Tick hz = 64;
constexpr Tick step = 8;
constexpr char spotters[] = "CCSPlayerPawn.m_bSpottedByMask";

struct Round {
    int number;
    Tick start, end;
};

struct Clip {
    Id id;
    int round, pov, slot, team;
    Tick start, end;
    std::optional<Tick> offset;
    std::vector<Span> blind;

    Json data() const {
        return {{"round_idx", round - 1}, {"round_number", round}, {"pov_idx", pov},
                {"player_slot", slot + 1}, {"user_id", slot}, {"steamid", std::to_string(id)},
                {"team_side", team == 2 ? "T" : "CT"}, {"start_tick", start}, {"end_tick", end},
                {"blind_intervals", blind}, {"server_tick_offset", offset ? Json(*offset) : Json(nullptr)}};
    }
};

struct Job {
    const Clip* viewer;
    std::vector<const Clip*> enemies;
    Tick start, end;

    Json data() const {
        std::ostringstream key;
        key << 'r' << std::setfill('0') << std::setw(2) << viewer->round
            << "-pov" << std::setw(2) << viewer->pov;
        Json opponents = Json::array();
        for (const Clip* enemy : enemies) opponents.push_back(enemy->data());
        return {{"key", key.str()}, {"start", start}, {"end", end},
                {"viewer", viewer->data()}, {"enemies", std::move(opponents)}};
    }
};

void check_cancel(const Options& opt) {
    if (opt.cancelled()) throw std::runtime_error("Stopped");
}

Id identity(const Json& value) {
    // Steam IDs are deliberately strings across the Node boundary. Never
    // accept a floating-point number that may already have lost precision.
    if (!value.is_string()) return 0;
    const auto& s = value.get_ref<const std::string&>();
    Id id = 0;
    const auto result = std::from_chars(s.data(), s.data() + s.size(), id);
    return result.ec == std::errc{} && result.ptr == s.data() + s.size() ? id : 0;
}

Json read_table(const Options& opt, const std::string& fields,
                const std::set<Span>& ranges, Tick stride) {
    check_cancel(opt);
    std::wstring query;
    for (const auto& span : ranges) {
        if (!query.empty()) query += L',';
        query += std::to_wstring(span.first) + L":" + std::to_wstring(span.second) +
                 L":" + std::to_wstring(stride);
    }
    if (query.empty()) throw std::runtime_error("No demo ticks selected");
    Json table = Json::parse(run_parser(opt, {opt.demo.wstring(), L"ticks", wide(fields), query}));
    const auto& ticks = table.at("tick");
    if (!ticks.is_array()) throw std::runtime_error("Invalid demo tick table");
    for (const auto& column : table) {
        if (!column.is_array() || column.size() != ticks.size())
            throw std::runtime_error("Mismatched demo tick columns");
    }
    return table;
}

std::vector<Round> rounds_for(const Json& events) {
    std::set<std::pair<Tick, int>> starts;
    std::map<int, Tick> latest;
    std::set<Tick> freezes, results, transitions;
    for (const auto& e : events) {
        const auto& type = e.at("event_name");
        const Tick at = e.at("tick").get<Tick>();
        if (type == "round_start") {
            const int number = e.at("round").get<int>();
            starts.emplace(at, number);
            latest[number] = std::max(latest[number], at);
        } else if (type == "round_freeze_end") freezes.insert(at);
        else if (type == "round_end") results.insert(at);
        else if (type == "round_officially_ended" || type == "cs_win_panel_match" ||
                 type == "cs_intermission") transitions.insert(at);
    }
    std::vector<Round> rounds;
    for (auto it = starts.begin(); it != starts.end(); ++it) {
        const auto [start, number] = *it;
        // Keep the final attempt after a restart. Even discarded attempts
        // delimit the preceding round, so leave them in the ordered starts.
        if (number < 1 || latest.at(number) != start) continue;
        const auto next = std::next(it);
        const Tick limit = next == starts.end() ? std::numeric_limits<Tick>::max() : next->first;
        const auto before = freezes.lower_bound(limit);
        if (before == freezes.begin()) continue;
        const Tick live = *std::prev(before);
        if (live < start) continue;
        const auto result = results.upper_bound(live);
        if (result == results.end() || *result >= limit) continue;
        const auto transition = transitions.lower_bound(*result);
        const Tick end = transition != transitions.end() && *transition <= limit
                             ? *transition : next != starts.end() ? limit : *result + 1;
        rounds.push_back({number, live, end});
    }
    if (rounds.empty()) throw std::runtime_error("No complete rounds with freeze-end events");
    return rounds;
}

Json smoke_intervals(const Json& events, const std::vector<Round>& rounds) {
    std::map<int, std::set<Tick>> expiries;
    std::multimap<Tick, const Json*> detonations;
    for (const auto& e : events) {
        if (e.at("event_name") == "smokegrenade_expired")
            expiries[e.at("entityid").get<int>()].insert(e.at("tick").get<Tick>());
        else if (e.at("event_name") == "smokegrenade_detonate")
            detonations.emplace(e.at("tick").get<Tick>(), &e);
    }
    Json smokes = Json::array();
    for (const auto& pair : detonations) {
        const auto start = pair.first;
        const auto* event = pair.second;
        const auto round = std::find_if(rounds.begin(), rounds.end(), [&](const Round& r) {
            return r.start <= start && start < r.end;
        });
        if (round == rounds.end()) continue;
        const auto& ends = expiries[event->at("entityid").get<int>()];
        const auto expiry = ends.upper_bound(start);
        const Tick end = expiry == ends.end() ? round->end : std::min(*expiry, round->end);
        std::array<double, 3> center{};
        for (std::size_t i = 0; i < center.size(); ++i) {
            const auto& coordinate = event->at(std::string(1, "xyz"[i]));
            if (!coordinate.is_number() || !std::isfinite(coordinate.get<double>()))
                throw std::runtime_error("Missing smoke position at tick " + std::to_string(start));
            center[i] = coordinate.get<double>();
        }
        center[2] += 60.0;
        smokes.push_back({{"start", start}, {"end", end}, {"center", center}});
    }
    return smokes;
}

std::vector<Clip> cameras(const Options& opt, const Json& events, const std::vector<Round>& rounds) {
    std::map<Id, std::set<Tick>> stops;
    std::map<Id, std::set<Span>> flashes;
    for (const auto& e : events) {
        const auto& type = e.at("event_name");
        Id id = e.contains("user_steamid") ? identity(e.at("user_steamid")) : 0;
        if (!id && e.contains("xuid")) id = identity(e.at("xuid"));
        if (!id) continue;
        const Tick tick = e.at("tick").get<Tick>();
        if (type == "player_death" || type == "player_disconnect") stops[id].insert(tick);
        if (type == "player_blind" && e.at("blind_duration").is_number()) {
            const double duration = e.at("blind_duration").get<double>();
            if (duration > 0 && std::isfinite(duration)) {
                const double length = std::min(std::ceil(duration * hz), 2147483648.0);
                flashes[id].emplace(tick, tick + static_cast<Tick>(length));
            }
        }
    }

    std::set<Span> requests;
    std::set<Tick> starts;
    for (const auto& r : rounds) {
        starts.insert(r.start);
        requests.emplace(r.start, r.start + 1);
        requests.emplace(r.end - 1, r.end);
    }
    const auto rows = read_table(opt, "team_num,is_alive,user_id,is_warmup_period,game_time", requests, 1);
    struct Member { int slot, team; };
    std::map<Tick, std::map<Id, Member>> roster;
    std::map<Tick, std::set<Tick>> offsets;
    std::map<Id, int> indices;
    for (std::size_t i = 0; i < rows.at("tick").size(); ++i) {
        const Tick tick = rows.at("tick").at(i).get<Tick>();
        const auto& time = rows.at("game_time").at(i);
        if (time.is_number()) {
            const double clock = std::nearbyint(time.get<double>() * hz);
            if (std::abs(clock) <= 2147483648.0) offsets[tick].insert(static_cast<Tick>(clock) - tick);
        }
        const Id id = identity(rows.at("steamid").at(i));
        const auto& team = rows.at("team_num").at(i);
        if (!starts.count(tick) || !id || rows.at("is_warmup_period").at(i) == true ||
            rows.at("is_alive").at(i) != true || (team != 2 && team != 3)) continue;
        const int slot = rows.at("user_id").at(i).get<int>();
        if (!roster[tick].emplace(id, Member{slot, team.get<int>()}).second)
            throw std::runtime_error("Duplicate camera snapshot at tick " + std::to_string(tick));
        indices.emplace(id, 0);
    }
    int index = 0;
    for (auto& entry : indices) entry.second = index++;

    std::vector<Clip> clips;
    for (const auto& r : rounds) {
        auto clocks = offsets[r.start];
        const auto& last = offsets[r.end - 1];
        clocks.insert(last.begin(), last.end());
        std::optional<Tick> offset;
        if (clocks.size() == 1 && !offsets[r.start].empty()) offset = *clocks.begin();
        std::set<int> slots;
        for (const auto& [id, member] : roster[r.start]) {
            if (member.slot < 0 || member.slot == std::numeric_limits<int>::max() ||
                !slots.insert(member.slot).second)
                throw std::runtime_error("Ambiguous controller ID at tick " + std::to_string(r.start));
            const auto& deaths = stops[id];
            const auto death = deaths.lower_bound(r.start);
            const Tick end = death == deaths.end() ? r.end : std::min(*death, r.end);
            if (end <= r.start) continue;
            Clip clip{id, r.number, indices.at(id), member.slot, member.team, r.start, end, offset, {}};
            for (const auto& flash : flashes[id]) {
                const Tick left = std::max(r.start, flash.first);
                const Tick right = std::min(end, flash.second);
                if (right <= left) continue;
                if (clip.blind.empty() || left > clip.blind.back().second)
                    clip.blind.emplace_back(left, right);
                else clip.blind.back().second = std::max(right, clip.blind.back().second);
            }
            clips.push_back(std::move(clip));
        }
    }
    if (clips.empty()) throw std::runtime_error("No living player cameras in complete, non-warmup rounds");
    return clips;
}

struct Pose {
    double x, y, z, height, pitch, yaw;
    bool scoped;
    std::vector<Id> observers;
};

double encounter(const Pose& view, const Pose& other, Id viewer) {
    // This heuristic only chooses a preview interval. Renderer mattes decide
    // which players and pixels are actually visible within that interval.
    constexpr double rad = 3.14159265358979323846 / 180.0;
    const double x = other.x - view.x, y = other.y - view.y;
    const double z = other.z + .84 * other.height - (view.z + view.height);
    const double distance = std::hypot(x, y, z);
    if (!std::isfinite(distance) || distance < 1) return 0;
    const double pitch = view.pitch * rad, yaw = view.yaw * rad;
    const double alignment = (x * std::cos(pitch) * std::cos(yaw) +
                              y * std::cos(pitch) * std::sin(yaw) - z * std::sin(pitch)) / distance;
    const double edge = std::cos((view.scoped ? 4 : 25) * rad);
    if (!(alignment > edge)) return 0;
    const auto& seen = other.observers;
    const double weight = std::find(seen.begin(), seen.end(), viewer) != seen.end() ? 8.0 : 1.0;
    const double centered = (alignment - edge) / (1 - edge), range = distance / 800.0;
    return weight * centered * centered / (1 + range * range);
}

Job preview(const Options& opt, const std::vector<Job>& jobs) {
    std::set<int> early;
    for (const auto& job : jobs) if (!job.enemies.empty()) early.insert(job.viewer->round);
    while (early.size() > 3) early.erase(std::prev(early.end()));
    struct Window { const Job* job; Tick first, end; };
    std::vector<Window> windows;
    std::set<Span> requested;
    for (const auto& job : jobs) {
        if (!early.count(job.viewer->round) || job.enemies.empty()) continue;
        Tick start = job.start;
        const auto add = [&](Tick end) {
            if (start < end) {
                windows.push_back({&job, start, end});
                requested.emplace(start, end);
            }
        };
        for (const auto& blind : job.viewer->blind) {
            add(blind.first);
            start = blind.second;
        }
        add(job.end);
    }
    if (windows.empty()) throw std::runtime_error("No unblinded preview with opponents in the first playable rounds");
    const Json rows = read_table(opt, std::string("X,Y,Z,pitch,yaw,is_alive,is_scoped,duck_amount,") +
                                 spotters, requested, step);
    std::map<Tick, std::map<Id, Pose>> poses;
    for (std::size_t i = 0; i < rows.at("tick").size(); ++i) {
        if (i % 1024 == 0) check_cancel(opt);
        if (rows.at("is_alive").at(i) != true) continue;
        const Id id = identity(rows.at("steamid").at(i));
        if (!id) continue;
        const auto number = [&](const char* field, double fallback = std::numeric_limits<double>::quiet_NaN()) {
            const auto& value = rows.at(field).at(i);
            return value.is_number() ? value.get<double>() : fallback;
        };
        Pose p{number("X"), number("Y"), number("Z"), 64 - 18 * number("duck_amount", 0),
               number("pitch"), number("yaw"), rows.at("is_scoped").at(i) == true, {}};
        for (const auto& observer : rows.at(spotters).at(i)) p.observers.push_back(identity(observer));
        poses[rows.at("tick").at(i).get<Tick>()][id] = std::move(p);
    }
    std::optional<Job> choice;
    std::tuple<bool, double, Tick> best{};
    for (const auto& [job, first, end] : windows) {
        check_cancel(opt);
        std::map<Tick, double> scores;
        for (Tick tick = first; tick < end; tick += step) {
            const auto snapshot = poses.find(tick);
            if (snapshot == poses.end()) continue;
            const auto& actors = snapshot->second;
            const auto viewer = actors.find(job->viewer->id);
            if (viewer == actors.end()) continue;
            double peak = 0;
            for (const Clip* enemy : job->enemies) {
                if (tick < enemy->start || tick >= enemy->end) continue;
                const auto actor = actors.find(enemy->id);
                if (actor != actors.end())
                    peak = std::max(peak, encounter(viewer->second, actor->second, viewer->first));
            }
            if (peak > 0) scores.emplace(tick, peak);
        }
        const Tick length = std::min(2 * hz, end - first);
        for (const auto& [tick, peak] : scores) {
            const Tick start = std::clamp(tick - length / 2, first, end - length);
            double support = 0;
            for (Tick t = tick - hz; t < tick + hz; t += step) {
                if (t < start || t >= start + length) continue;
                const auto sample = scores.find(t);
                if (sample != scores.end()) support += sample->second;
            }
            const auto rank = std::make_tuple(length == 2 * hz, peak + support / 8, -tick);
            if (!choice || rank > best) {
                best = rank;
                choice = *job;
                choice->start = start;
                choice->end = start + length;
            }
        }
    }
    if (!choice) throw std::runtime_error("No nearby opponent in the first playable rounds. Try full export.");
    return *choice;
}
} // namespace

Json plan_demo(const Options& opt) {
    check_cancel(opt);
    auto ext = opt.demo.extension().wstring();
    for (auto& ch : ext) if (ch >= L'A' && ch <= L'Z') ch = static_cast<wchar_t>(ch + (L'a' - L'A'));
    if (ext != L".dem" || !fs::is_regular_file(opt.demo))
        throw std::runtime_error("Select a local unpacked CS2 .dem file");
    char header[8]{};
    std::ifstream input(opt.demo, std::ios::binary);
    if (!input.read(header, sizeof header) || std::memcmp(header, "PBDEMS2", sizeof header))
        throw std::runtime_error("Expected an unpacked CS2 demo with a PBDEMS2 header");
    input.close();
    opt.log("Reading demo events and round boundaries...");
    std::wstring names = L"round_start,round_freeze_end,round_end,round_officially_ended,"
                         L"cs_win_panel_match,cs_intermission,player_death,player_disconnect,player_blind";
    if (opt.mode != "plan") names += L",smokegrenade_detonate,smokegrenade_expired";
    const Json parsed = Json::parse(run_parser(opt, {opt.demo.wstring(), L"events", names}));
    const std::string map = parsed.value("map", std::string{});
    if (map.empty() || map.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")
        != std::string::npos) throw std::runtime_error("Missing or unsupported map name");
    const auto& events = parsed.at("events");
    const auto rounds = rounds_for(events);
    const auto clips = cameras(opt, events, rounds);
    std::vector<Job> jobs;
    std::set<Id> players;
    std::set<int> played;
    for (const auto& clip : clips) {
        players.insert(clip.id);
        played.insert(clip.round);
        Job job{&clip, {}, clip.start, clip.end};
        for (const auto& other : clips)
            if (clip.round == other.round && clip.team != other.team) job.enemies.push_back(&other);
        jobs.push_back(std::move(job));
    }
    if (opt.mode == "test") {
        opt.log("Selecting a two-second preview from the first playable rounds...");
        jobs = {preview(opt, jobs)};
    }
    Json output = Json::array();
    Tick frames = 0;
    for (const auto& job : jobs) {
        check_cancel(opt);
        frames += job.end - job.start;
        output.push_back(job.data());
    }
    return {{"map", map}, {"players", players.size()}, {"rounds", played.size()},
            {"views", jobs.size()}, {"frames", frames}, {"jobs", std::move(output)},
            {"smokes", opt.mode == "plan" ? Json::array() : smoke_intervals(events, rounds)}};
}
} // namespace rc
