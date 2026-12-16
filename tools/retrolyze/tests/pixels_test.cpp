#include "../src/replay.hpp"

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <iostream>
#include <random>
#include <stdexcept>
#include <vector>

namespace {
using rc::Json;
using rc::Plane;
using rc::Result;

void check(bool ok, const char* message) {
    if (!ok) throw std::runtime_error(message);
}

struct Fixture {
    std::mt19937_64 rng{41};
    Json job = Json::parse(R"({
        "key":"r01-pov00", "start":100, "end":200,
        "viewer":{"pov_idx":0,"team_side":"CT","start_tick":100,"end_tick":200,
                  "server_tick_offset":25,"blind_intervals":[[101,102]]},
        "enemies":[{"pov_idx":1,"team_side":"T","start_tick":100,"end_tick":200},
                   {"pov_idx":2,"team_side":"T","start_tick":100,"end_tick":200}]
    })");
    Json meta = Json::parse(R"({
        "index":7, "tick":100.25, "demoTick":100, "valid":true, "eye":[0,0,60],
        "subjects":[{"alive":true,"eye":[1000,0,60],"origin":[1000,0,0],
                    "attachments":{"hand":{"position":{"x":1000,"y":2,"z":30}}}},
                    {"alive":true,"eye":[0,1000,60],"origin":[0,1000,0]}]
    })");
    Json smokes = Json::array();
    std::vector<Plane> layers;

    explicit Fixture(int w = 32, int h = 24) {
        for (int i = 0; i < 7; ++i) {
            const int channels = i == 0 ? 3 : 1;
            layers.push_back({w, h, channels, std::vector<std::uint8_t>(
                static_cast<std::size_t>(w) * h * channels, i == 4 ? 255 : (i == 0 ? 37 : 0))});
        }
    }
    std::uint8_t& pixel(int layer, int x, int y) {
        return layers.at(layer).data.at(y * layers.at(layer).width + x);
    }
    Result run() {
        rc::ViewTimeline single;
        return rc::process_frame(job, meta, smokes, layers, rng, single);
    }
    void rejects() {
        try { run(); }
        catch (const std::invalid_argument&) { return; }
        throw std::runtime_error("Invalid input accepted");
    }
};

void visibility() {
    Fixture f;
    for (int y = 2; y < 6; ++y) {
        for (int x = 2; x < 6; ++x) {
            f.pixel(5, x, y) = 255;
            f.pixel(6, x + 2, y + 2) = 255;
            if (y == 2) f.pixel(1, x, y) = 255;
        }
    }
    f.pixel(5, 17, 17) = 128;
    f.pixel(2, 2, 2) = 128;
    f.pixel(3, 3, 2) = 128;
    f.pixel(3, 4, 2) = 127;
    f.meta["windows"] = {{"pov01", {-96, -104, 128, 128}}, {"pov02", {0, 0, 128, 128}}};
    const auto result = f.run();
    check(result.samples.size() == 2 && result.small == 0, "Expected two silhouettes");
    const auto& sample = result.samples[0];
    const auto& a = sample.annotation;
    const auto& b = result.samples[1].annotation;
    check(a.at("body").at("pixels") == 11 && b.at("body").at("pixels") == 12, "Overlap");
    check(a.at("head").at("pixels") == 2 && b.at("head").at("state") == "unknown", "Head");
    check(a.at("head").at("crop").at("xywh") == Json::array({100, 106, 2, 1}), "Head mapping");
    check(a.at("points_xyz").at("hand") == Json::parse("[[1000,2,30]]"), "Attachment");
    check(a.at("server_tick") == 125 && a.at("tick_fraction") == 0.25, "Clock");
    check(sample.image.data[0] == 114 && sample.image.data.back() == 37, "Scene padding");
    check(sample.cutout.data[4 * (106 * 128 + 100) + 3] == 255, "Alpha");
    check(sample.cutout.data[4 * (108 * 128 + 100) + 3] == 0, "Overlap alpha");

    f.smokes = Json::parse(R"([{"start":100,"end":101,"center":[500,0,60]}])");
    const auto partial = f.run();
    check(partial.flag == "smoke_partial" && partial.samples.size() == 1 &&
          partial.samples.front().annotation.at("player") == "pov02", "Partial smoke");
    f.smokes.at(0)["center"] = {0, 0, 60};
    check(f.run().flag == "smoke", "Smoke at camera");
    f.smokes.at(0)["end"] = 100.25;
    check(f.run().samples.size() == 2, "Smoke expiry");
    f.meta["tick"] = 101.0;
    check(f.run().flag == "flash", "Flash");
    f.meta["tick"] = 200.0;
    check(f.run().flag == "outside_view", "Clip boundary");
    f.meta["tick"] = 100.25;
    f.meta["windows"]["pov01"] = {-97, -104, 128, 128};
    f.rejects();
    f.meta["windows"]["pov01"] = {-96, -104, 127, 128};
    f.rejects();
    f.meta.at("subjects").at(0)["alive"] = false;
    f.job.at("enemies").at(1)["team_side"] = "CT";
    check(f.run().samples.empty(), "Dead players or teammates");
}

void replayed_frames() {
    Fixture f(160,160);
    f.job["viewer"]["blind_intervals"] = Json::array();
    for (int x=30;x<40;++x) f.pixel(5,x,55)=255;
    rc::ViewTimeline timeline;
    auto frame=[&](int i, double tick, bool valid=true) {
        f.meta["index"]=i;
        f.meta["tick"]=tick;
        f.meta["demoTick"]=static_cast<int>(tick);
        f.meta["valid"]=valid;
        return rc::process_frame(f.job,f.meta,f.smokes,f.layers,f.rng,timeline);
    };
    check(frame(16,100.25).samples.size()==1, "First timestamp");
    check(frame(17,101.25).samples.size()==1, "Second timestamp");
    const auto state=f.rng;
    check(frame(18,77.25,false).flag=="outside_view", "Invalid camera during seek");
    check(frame(19,100.25).flag=="repeated_time", "Earlier repeated timestamp");
    check(frame(20,101.25).flag=="repeated_time", "Repeated timestamp");
    check(f.rng==state, "Repeated frames changed random placements");
    const auto next=frame(21,102.25);
    check(next.samples.at(0).annotation.at("frame_id")==21, "Frame index shifted");
    check(frame(22,102.5).samples.size()==1, "Distinct fraction of a tick");
    try { frame(23,101.75); }
    catch (const std::runtime_error&) { return; }
    throw std::runtime_error("Unseen out-of-order timestamp accepted");
}

void reduction() {
    Fixture f(256, 256);
    // Source bin (0,0) contains two foreground samples and two background samples.
    f.pixel(5, 0, 0) = f.pixel(5, 1, 0) = f.pixel(1, 0, 0) = 255;
    for (int x = 248; x < 256; ++x) f.pixel(5, x, 255) = 255;
    auto& rgb = f.layers[0].data;
    rgb[0] = 0;
    rgb[3] = 1;
    rgb[1] = 1;
    rgb[4] = 2;
    const auto result = f.run();
    check(result.samples.size() == 1, "Ten-pixel foreground");
    const auto& sample = result.samples[0];
    check(sample.cutout.data[0] == 0 && sample.cutout.data[1] == 2, "Ties to even");
    check(sample.cutout.data[3] == 128 && sample.image.data[0] == 19, "Mixed scene");
    check(sample.annotation.at("scale") == 0.5, "Downsampling");
    check(sample.annotation.at("head").at("crop").at("xywh") == Json::array({0, 0, 1, 1}),
          "Isolated head sample lost");
    f.pixel(5, 0, 0) = 127;
    check(f.run().small == 1, "Minimum area");
}

void placement() {
    Fixture f(241, 165);
    for (int x = 120; x < 130; ++x) f.pixel(5, x, 60) = 255;
    int min_x = 128, max_x = 0;
    for (int i = 0; i < 64; ++i) {
        const auto result = f.run();
        const auto& win = result.samples.at(0).annotation.at("window_xywh");
        const int x = win.at(0).get<int>(), y = win.at(1).get<int>();
        check(2 <= x && x <= 113 && 0 <= y && y <= 37, "Invalid random placement");
        min_x = std::min(min_x, x);
        max_x = std::max(max_x, x);
    }
    check(max_x - min_x > 60, "Repeated center placement");
    f.layers[1].data.pop_back();
    f.rejects();
}
} // namespace

int main() {
    try {
        visibility();
        replayed_frames();
        reduction();
        placement();
        std::cout << "Pixel tests passed\n";
        return 0;
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
