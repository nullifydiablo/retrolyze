#include "../src/takes.hpp"

#include <iostream>
#include <string>

namespace fs = std::filesystem;
using namespace std::chrono_literals;

template<class Action>
void rejects(Action action, const std::string& reason) {
    try {
        action();
    } catch (const std::runtime_error& ex) {
        if (std::string(ex.what()).find(reason) == 0) return;
        throw;
    }
    throw std::runtime_error("Missing expected failure: " + reason);
}

int main() try {
    const auto root = fs::current_path() / ("test clips-" + std::to_string(GetCurrentProcessId()));
    if (!fs::create_directory(root)) throw std::runtime_error("Test folder exists");
    struct Cleanup {
        fs::path folder;
        ~Cleanup() { std::error_code ignored; fs::remove_all(folder, ignored); }
    } cleanup{root};

    const auto clip = root / "r01-pov04";
    rejects([&]{ rc::completed_take(clip, []{}, 0ms); }, "No completed video");
    rejects([&]{ rc::completed_take(clip, []{ throw std::runtime_error("Stopped"); }); }, "Stopped");
    // HLAE may send its start event before the folder appears on disk.
    int polls = 0;
    const auto found = rc::completed_take(clip, [&]{
        if (++polls == 2) {
            fs::create_directories(clip / "take0000");
            fs::create_directory(clip / "take0000-backup");
        }
    }, 2s);
    if (found != clip / "take0000") throw std::runtime_error("Incorrect take selected");
    rejects([&]{ rc::validate_take(found, root); }, "Recorder wrote outside");
    fs::create_directory(clip / "take0001");
    rejects([&]{ rc::completed_take(clip, []{}, 0ms); }, "Unexpected additional");
    return 0;
} catch (const std::exception& ex) {
    std::cerr << ex.what() << '\n';
    return 1;
}
