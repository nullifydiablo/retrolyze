#include "replay.hpp"

#include <algorithm>
#include <array>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <limits>
#include <random>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

namespace rc {
namespace {

constexpr int size = 128;
constexpr int min_pixels = 10;
constexpr int padding = 114;
constexpr double smoke_radius = 144.0;
using Byte = std::uint8_t;
using Point = std::array<double, 3>;

void require(bool ok, const char* message) {
    if (!ok) throw std::invalid_argument(message);
}

std::string pov(const Json& clip) {
    const auto id = clip.at("pov_idx").get<int>();
    require(id >= 0, "Negative POV index");
    return (id < 10 ? "pov0" : "pov") + std::to_string(id);
}

bool in_clip(const Json& clip, double tick) {
    return clip.at("start_tick").get<double>() <= tick && tick < clip.at("end_tick").get<double>();
}

bool usable(const Json& viewer, double tick) {
    if (!in_clip(viewer, tick)) return false;
    if (viewer.contains("blind_intervals")) {
        for (const auto& span : viewer.at("blind_intervals")) {
            if (span.at(0).get<double>() <= tick && tick < span.at(1).get<double>()) return false;
        }
    }
    return true;
}

Point xyz(const Json& value) {
    require(value.is_array() && value.size() == 3, "Expected one xyz position");
    Point p{};
    for (std::size_t axis = 0; axis < p.size(); ++axis) {
        const auto& v = value.at(axis);
        require(v.is_number() && std::isfinite(v.get<double>()), "Expected finite xyz values");
        p[axis] = v.get<double>();
    }
    return p;
}

Json player_groups(const Json& actor) {
    Json groups = Json::object();
    for (const char* name : {"eye", "origin"}) {
        if (actor.contains(name) && !actor.at(name).is_null()) {
            groups[name] = Json::array({xyz(actor.at(name))});
        }
    }
    if (!actor.contains("attachments") || actor.at("attachments").is_null()) return groups;
    const auto& attachments = actor.at("attachments");
    require(attachments.is_object(), "Expected named attachment coordinates");
    for (auto it = attachments.begin(); it != attachments.end(); ++it) {
        const auto& name = it.key();
        require(name.find_first_not_of(" \t\r\n\v\f") != std::string::npos &&
                name != "eye" && name != "origin", "Invalid or reserved attachment name");
        if (it->is_null()) continue;
        const auto& p = it->is_object() && it->contains("position") ? it->at("position") : *it;
        groups[name] = Json::array({p.is_object()
            ? xyz(Json::array({p.at("x"), p.at("y"), p.at("z")})) : xyz(p)});
    }
    return groups;
}

Point subtract(const Point& a, const Point& b) {
    return {a[0] - b[0], a[1] - b[1], a[2] - b[2]};
}

double dot(const Point& a, const Point& b) {
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
}

// Reject a subject if any recorded segment touches an active smoke sphere.
// A missing pose in smoke is also ambiguous.
bool obscured(const Point& eye, const Json& groups, const std::vector<Point>& centers) {
    if (centers.empty()) return false;
    if (groups.empty()) return true;
    for (const auto& group : groups) {
        for (const auto& sample : group) {
            const Point direction = subtract(xyz(sample), eye);
            const double length2 = dot(direction, direction);
            for (const Point& center : centers) {
                const Point offset = subtract(center, eye);
                const double t = length2 > 0.0
                    ? std::clamp(dot(direction, offset) / length2, 0.0, 1.0) : 0.0;
                const Point delta = {direction[0] * t - offset[0], direction[1] * t - offset[1],
                                     direction[2] * t - offset[2]};
                if (dot(delta, delta) <= smoke_radius * smoke_radius) return true;
            }
        }
    }
    return false;
}

struct Box {
    int x0 = std::numeric_limits<int>::max(), y0 = std::numeric_limits<int>::max();
    int x1 = 0, y1 = 0;

    void add(int x, int y) {
        x0 = std::min(x0, x);
        y0 = std::min(y0, y);
        x1 = std::max(x1, x + 1);
        y1 = std::max(y1, y + 1);
    }
    Json bounds() const {
        if (x1 <= x0) return nullptr;
        const int w = x1 - x0, h = y1 - y0;
        return {{"xywh", {x0, y0, w, h}}, {"center", {x0 + w / 2.0, y0 + h / 2.0}}};
    }
};

struct Measurement {
    Box source, crop;
    std::size_t count = 0;

    void add(int x, int y, int u, int v) {
        source.add(x, y);
        crop.add(u, v);
        ++count;
    }
    Json json() const {
        return {{"pixels", count}, {"source", source.bounds()}, {"crop", crop.bounds()}};
    }
};

struct Window {
    int left, top, side;
};

int origin(int start, int end, int extent, int side, std::mt19937_64& rng,
           const Json* override_window, int axis) {
    // Inclusive range that retains the subject and as much real scenery as possible.
    const int low = std::max(end - side, std::min(0, extent - side));
    const int high = std::min(start, std::max(0, extent - side));
    if (!override_window) return std::uniform_int_distribution<int>(low, high)(rng);
    const auto& value = override_window->at(axis);
    require(value.is_number_integer() && value.get<double>() >= low &&
            value.get<double>() <= high, "Replay window outside valid crop range");
    return value.get<int>();
}

Window placement(const Box& box, const Plane& rgb, const Json& meta,
                 const std::string& player, std::mt19937_64& rng) {
    const int side = std::max({size, box.x1 - box.x0, box.y1 - box.y0});
    const Json* supplied = nullptr;
    if (meta.contains("windows")) {
        const auto& windows = meta.at("windows");
        require(windows.is_object(), "Expected windows keyed by player");
        if (windows.contains(player)) {
            supplied = &windows.at(player);
            require(supplied->is_array() && supplied->size() == 4 &&
                    supplied->at(2).is_number_integer() && supplied->at(2) == side &&
                    supplied->at(3).is_number_integer() && supplied->at(3) == side,
                    "Replay window has incorrect dimensions");
        }
    }
    return {origin(box.x0, box.x1, rgb.width, side, rng, supplied, 0),
            origin(box.y0, box.y1, rgb.height, side, rng, supplied, 1), side};
}

// Integer round-to-nearest, ties-to-even, matching numpy.rint.
Byte mean(std::uint64_t sum, std::uint64_t count) {
    const auto q = sum / count, r = sum % count;
    return static_cast<Byte>(q + (r > count - r || (r == count - r && (q & 1))));
}

struct Bin {
    std::uint64_t scene[3]{}, subject[3]{}, recorded = 0, foreground = 0;
};

struct Pixel {
    int x, y;
};

struct Visible {
    bool present = false;
    Box box;
    std::vector<Pixel> pixels;
};

Visible collect(const std::vector<Plane>& layers, const std::vector<std::size_t>& alive,
                std::size_t actor) {
    const auto* body = layers[5 + actor].data.data();
    const auto* view = layers[2].data.data();
    const auto* black = layers[3].data.data();
    const auto* white = layers[4].data.data();
    const auto width = static_cast<std::size_t>(layers[0].width);
    const std::size_t n = layers[1].data.size();
    Visible out;
    auto visit = [&](std::size_t i) {
        if (body[i] < 128 || view[i] >= 128 || int(white[i]) - int(black[i]) < 128) return;
        out.present = true;
        for (const auto other : alive) {
            if (actor != other && layers[5 + other].data[i] >= 128) return;
        }
        const int x = static_cast<int>(i % width), y = static_cast<int>(i / width);
        out.box.add(x, y);
        out.pixels.push_back({x, y});
    };
    // Most body planes are empty. Skip eight sub-threshold samples at a time
    // without requiring aligned data or overreading the final partial block.
    std::size_t i = 0;
    for (; i + 8 <= n; i += 8) {
        std::uint64_t block;
        std::memcpy(&block, body + i, sizeof block);
        if ((block & 0x8080808080808080ULL) == 0) continue;
        for (std::size_t j = i; j < i + 8; ++j) visit(j);
    }
    for (; i < n; ++i) visit(i);
    return out;
}

// Native windows copy complete RGB rows. Larger windows use one shared
// centre-to-bin map for scene RGB, foreground colour, alpha and both boxes.
Sample crop(const Plane& rgb, const Plane& heads, const Visible& body, Window w) {
    Sample out;
    out.image = {size, size, 3, std::vector<Byte>(size * size * 3, padding)};
    out.cutout = {size, size, 4, std::vector<Byte>(size * size * 4)};
    auto& image = out.image.data;
    auto& cutout = out.cutout.data;
    const int x0 = std::max(w.left, 0), y0 = std::max(w.top, 0);
    const int x1 = std::min(w.left + w.side, rgb.width), y1 = std::min(w.top + w.side, rgb.height);
    const bool native = w.side == size;
    std::vector<Bin> bins;
    std::vector<int> mapping;
    std::array<std::uint64_t, size> weights{};
    if (native) {
        for (int y = y0; y < y1; ++y) {
            const auto src = (static_cast<std::size_t>(y) * rgb.width + x0) * 3;
            const auto dst = ((y - w.top) * size + x0 - w.left) * 3;
            std::memcpy(image.data() + dst, rgb.data.data() + src, (x1 - x0) * 3);
        }
    } else {
        bins.resize(size * size);
        mapping.resize(w.side);
        for (int i = 0; i < w.side; ++i) {
            mapping[i] = static_cast<int>(((2LL * i + 1) * size) / (2LL * w.side));
            ++weights[mapping[i]];
        }
        for (int y = y0; y < y1; ++y) {
            const int row = mapping[y - w.top] * size;
            auto src = (static_cast<std::size_t>(y) * rgb.width + x0) * 3;
            for (int x = x0; x < x1; ++x, src += 3) {
                auto& bin = bins[row + mapping[x - w.left]];
                ++bin.recorded;
                for (int c = 0; c < 3; ++c) bin.scene[c] += rgb.data[src + c];
            }
        }
    }
    Measurement silhouette, head;
    for (const auto& point : body.pixels) {
        const int x = point.x - w.left, y = point.y - w.top;
        const int u = native ? x : mapping[x], v = native ? y : mapping[y];
        const auto src = static_cast<std::size_t>(point.y) * rgb.width + point.x;
        const int dst = v * size + u;
        silhouette.add(point.x, point.y, u, v);
        if (heads.data[src] >= 128) head.add(point.x, point.y, u, v);
        if (native) {
            std::memcpy(cutout.data() + dst * 4, rgb.data.data() + src * 3, 3);
            cutout[dst * 4 + 3] = 255;
        } else {
            auto& bin = bins[dst];
            ++bin.foreground;
            for (int c = 0; c < 3; ++c) bin.subject[c] += rgb.data[src * 3 + c];
        }
    }
    for (std::size_t i = 0; i < bins.size(); ++i) {
        const auto& bin = bins[i];
        const auto area = weights[i / size] * weights[i % size];
        const auto fill = (area - bin.recorded) * padding;
        for (int c = 0; c < 3; ++c) {
            image[3 * i + c] = mean(bin.scene[c] + fill, area);
            if (bin.foreground) cutout[4 * i + c] = mean(bin.subject[c], bin.foreground);
        }
        if (bin.foreground) {
            cutout[4 * i + 3] = std::max<Byte>(1, mean(255 * bin.foreground, area));
        }
    }

    auto& row = out.annotation;
    row["window_xywh"] = {w.left, w.top, w.side, w.side};
    row["frame_wh"] = {rgb.width, rgb.height};
    row["scale"] = static_cast<double>(size) / w.side;
    row["depth_checked"] = false;
    row["body"] = silhouette.json();
    if (head.count) {
        row["head"] = head.json();
        row["head"]["state"] = "visible";
    } else {
        // Unknown skins can have an empty head layer, even when the head is visible.
        row["head"] = {{"state", "unknown"}, {"pixels", nullptr},
                       {"source", nullptr}, {"crop", nullptr}};
    }
    return out;
}

void validate_layers(const std::vector<Plane>& layers, std::size_t actors, const Json& meta) {
    require(layers.size() == actors + 5, "Unexpected number of recording planes");
    const auto& rgb = layers[0];
    require(rgb.width > 0 && rgb.height > 0, "Invalid recording size");
    require(meta.value("width", rgb.width) == rgb.width && meta.value("height", rgb.height) == rgb.height,
            "Camera and recording dimensions disagree");
    const auto area = static_cast<std::size_t>(rgb.width) * rgb.height;
    for (std::size_t i = 0; i < layers.size(); ++i) {
        const auto& layer = layers[i];
        const int channels = i == 0 ? 3 : 1;
        require(layer.width == rgb.width && layer.height == rgb.height &&
                layer.channels == channels && layer.data.size() == area * channels,
                "Invalid recording plane dimensions");
    }
}

} // namespace

bool ViewTimeline::accept(double tick) {
    require(std::isfinite(tick), "Invalid demo time");
    if (!accepted_.empty() && tick <= accepted_.back()) {
        if (std::binary_search(accepted_.begin(), accepted_.end(), tick)) return false;
        throw std::runtime_error("Demo time moved backwards to an unseen timestamp");
    }
    accepted_.push_back(tick);
    return true;
}

Result process_frame(const Json& job, const Json& meta, const Json& smokes,
                     const std::vector<Plane>& layers, std::mt19937_64& rng, ViewTimeline& timeline) {
    Result result;
    const auto& viewer = job.at("viewer");
    const auto& enemies = job.at("enemies");
    const double tick = meta.at("tick").get<double>();
    require(std::isfinite(tick), "Invalid demo time");
    validate_layers(layers, enemies.size(), meta);
    if (!meta.value("valid", false) || tick < job.at("start").get<double>() ||
        tick >= job.at("end").get<double>()) {
        result.flag = "outside_view";
        return result;
    }
    if (!timeline.accept(tick)) {
        result.flag = "repeated_time";
        return result;
    }
    if (!usable(viewer, tick)) {
        result.flag = "flash";
        return result;
    }
    const auto& subjects = meta.at("subjects");
    require(enemies.is_array() && subjects.is_array() && enemies.size() == subjects.size(),
            "POV and subject roster disagree");
    std::vector<std::size_t> alive;
    for (std::size_t i = 0; i < subjects.size(); ++i) {
        const auto& actor = subjects.at(i);
        const auto& clip = enemies.at(i);
        if (!actor.is_null() && actor.value("alive", false) && in_clip(clip, tick) &&
            clip.at("team_side") != viewer.at("team_side")) alive.push_back(i);
    }
    if (alive.empty()) return result;
    std::vector<Point> centers;
    for (const auto& smoke : smokes) {
        if (smoke.at("start").get<double>() <= tick && tick < smoke.at("end").get<double>()) {
            centers.push_back(xyz(smoke.at("center")));
        }
    }
    const auto eye = xyz(meta.at("eye"));
    const auto camera = pov(viewer);
    std::vector<std::string> seen;
    for (const auto i : alive) {
        const auto visible = collect(layers, alive, i);
        if (!visible.present) continue;
        auto groups = player_groups(subjects.at(i));
        if (obscured(eye, groups, centers)) {
            result.flag = "smoke";
            continue;
        }
        const auto player = pov(enemies.at(i));
        require(player != camera && std::find(seen.begin(), seen.end(), player) == seen.end(),
                "Self or duplicate subject");
        seen.push_back(player);
        if (visible.pixels.size() < min_pixels) {
            ++result.small;
            continue;
        }
        const auto window = placement(visible.box, layers[0], meta, player, rng);
        auto sample = crop(layers[0], layers[1], visible, window);
        auto& row = sample.annotation;
        row["sequence"] = job.at("key");
        row["pov"] = camera;
        row["frame_id"] = meta.at("index");
        row["tick"] = tick;
        row["player"] = player;
        row["points_xyz"] = std::move(groups);
        row["camera_xyz"] = meta.at("eye");
        if (meta.contains("demoTick")) {
            const auto demo_tick = meta.at("demoTick").get<int>();
            row["demo_tick"] = demo_tick;
            row["tick_fraction"] = tick - demo_tick;
            row["server_tick"] = nullptr;
            if (viewer.contains("server_tick_offset") && !viewer.at("server_tick_offset").is_null()) {
                row["server_tick"] = viewer.at("server_tick_offset").get<std::int64_t>() + demo_tick;
            }
            row["visibility"] = "rendered_matte";
            row["head_method"] = "material_intersection";
        }
        result.samples.push_back(std::move(sample));
    }
    if (!seen.empty() && result.flag == "smoke") result.flag = "smoke_partial";
    return result;
}
} // namespace rc
