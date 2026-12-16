#pragma once

#include <nlohmann/json.hpp>
#include <cstdint>
#include <filesystem>
#include <functional>
#include <random>
#include <string>
#include <vector>

namespace rc {
namespace fs = std::filesystem;
using Json = nlohmann::json;

struct Options {
    fs::path demo, out, hlae, recording, mesh, cache, report, windows;
    std::string mode = "plan";
    bool keep = false, rays = false;
    unsigned threads = 0;
    std::uint64_t seed = 0;
    std::function<void(const std::string&)> log = [](const std::string&) {};
    std::function<bool()> cancelled = [] { return false; };
};

struct Plane {
    int width = 0, height = 0, channels = 0;
    std::vector<std::uint8_t> data;
};
struct Sample {
    Plane image, cutout;
    Json annotation;
};
struct Result {
    std::vector<Sample> samples;
    int small = 0;
    std::string flag;
};
using Save = std::function<void(const fs::path&, const Json&, const Json&)>;
fs::path app_dir();
std::string utf8(std::wstring s);
std::wstring wide(std::string s);
std::string read_text(const fs::path& file);
void write_text(const fs::path& file, const std::string& text);
std::string sha256(const fs::path& file);
void launch_hlae(const fs::path& exe, const fs::path& game, const fs::path& steam,
                 const fs::path& script, bool debug);
std::string run_parser(const Options& opt, const std::vector<std::wstring>& args);
Json plan_demo(const Options& opt);
void record(const Options& opt, const Json& plan, const fs::path& game,
            const fs::path& steam, const Save& save);
Result process_frame(const Json& job, const Json& meta, const Json& smokes,
                     const std::vector<Plane>& layers, std::mt19937_64& rng);
Json run(const Options& opt);
fs::path find_game();
int gui();
} // namespace rc
