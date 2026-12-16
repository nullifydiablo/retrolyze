#pragma once
#include "replay.hpp"
#include <windows.h>
#include <memory>

namespace rc {
struct Handle {
    HANDLE h = nullptr;
    Handle() = default;
    explicit Handle(HANDLE value) : h(value) {}
    Handle(const Handle&) = delete;
    Handle& operator=(const Handle&) = delete;
    ~Handle() { close(); }
    void close() {
        if (h && h != INVALID_HANDLE_VALUE) CloseHandle(h);
        h = nullptr;
    }
};

class Pipe {
    Handle process_, output_;
    std::string name_;
public:
    Pipe(const fs::path&, const std::vector<std::wstring>&);
    ~Pipe();
    DWORD read(void*, DWORD);
    void stop();
    void finish();
};
fs::path steam_path();
std::string normalized(const fs::path&);
void check_stop(const Options&);
void save_png(const fs::path&, Plane&);
void decode(const Options&, const fs::path&, size_t, const Json&,
            const std::function<void(size_t,const std::vector<Plane>&)>&);
} // namespace rc
