#pragma once

#include <windows.h>
#include <chrono>
#include <filesystem>
#include <functional>
#include <stdexcept>
#include <thread>

namespace rc {
namespace fs = std::filesystem;

inline bool ordinary_directory(const fs::path& path) {
    const auto f = GetFileAttributesW(path.c_str());
    return f != INVALID_FILE_ATTRIBUTES && (f & FILE_ATTRIBUTE_DIRECTORY) && !(f & FILE_ATTRIBUTE_REPARSE_POINT);
}

inline void validate_take(const fs::path& take, const fs::path& clip) {
    if (take.empty() || !take.is_absolute() || !ordinary_directory(take) ||
        !ordinary_directory(clip) || take.parent_path() != clip)
        throw std::runtime_error("Recorder wrote outside this view's folder.");
}

inline fs::path completed_take(const fs::path& clip, const std::function<void()>& check,
                               std::chrono::milliseconds timeout = std::chrono::seconds(10)) {
    using Timer = std::chrono::steady_clock;
    // The start notification can arrive before FFmpeg has made its output folder.
    // Resolve the single take from our own fresh clip directory only after recordEnd.
    const auto deadline = Timer::now() + timeout;
    do {
        check();
        fs::path take;
        if (ordinary_directory(clip)) {
            for (const auto& entry : fs::directory_iterator(clip)) {
                const auto name = entry.path().filename().wstring();
                if (name.size() <= 4 || name.compare(0, 4, L"take") != 0 ||
                    name.find_first_not_of(L"0123456789", 4) != std::wstring::npos) continue;
                if (!take.empty()) throw std::runtime_error("Unexpected additional recording in this view.");
                take = clip / entry.path().filename();
                validate_take(take, clip);
            }
        }
        if (!take.empty()) return take;
        if (Timer::now() >= deadline) break;
        std::this_thread::sleep_for(std::chrono::milliseconds(50));
    } while (Timer::now() < deadline);
    throw std::runtime_error("No completed video folder in " + clip.u8string());
}
} // namespace rc
