// The replay bridge accepts exactly one authenticated, local recording session.
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <winsock2.h>
#include <windows.h>
#include <bcrypt.h>
#include <tlhelp32.h>
#include <wincrypt.h>

#include "replay.hpp"
#include "takes.hpp"

#include <algorithm>
#include <array>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <cwchar>
#include <filesystem>
#include <functional>
#include <future>
#include <map>
#include <set>
#include <stdexcept>
#include <string>
#include <system_error>
#include <thread>
#include <utility>

namespace rc {
namespace {
using namespace std::chrono_literals;
using Clock = std::chrono::steady_clock;
using Check = std::function<void()>;

void require(bool ok, const std::string& message) {
    if (!ok) throw std::runtime_error(message);
}

void check_player() {
    HANDLE list = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    require(list != INVALID_HANDLE_VALUE, "Unable to check Steam and CS2 processes.");
    PROCESSENTRY32W item{};
    item.dwSize = sizeof(item);
    bool steam = false, game = false;
    for (BOOL ok = Process32FirstW(list, &item); ok; ok = Process32NextW(list, &item)) {
        steam |= _wcsicmp(item.szExeFile, L"steam.exe") == 0;
        game |= _wcsicmp(item.szExeFile, L"cs2.exe") == 0;
    }
    const DWORD error = GetLastError();
    CloseHandle(list);
    require(error == ERROR_NO_MORE_FILES, "Unable to check Steam and CS2 processes.");
    require(steam && !game, "Close CS2 and leave Steam running before recording.");
}

fs::path renderer(const Options& opt) {
    const auto exe = opt.hlae.empty() ? app_dir() / L"HLAE/HLAE.exe" : opt.hlae;
    const auto dir = exe.parent_path();
    require(sha256(exe) == "d492a6cedf4ddc1a6e79e0f4435ef25b711ad1b3978d0af3ad676f65a7813206" &&
            sha256(dir / L"x64/AfxHookSource2.dll") == "e36e1d6a19ebb7913b9e227a37bb0cf982ba895484ad9a83ac8beaf99d2ffea6",
            "Use the verified HLAE 2.193.2 installation.");
    require(sha256(dir / L"ffmpeg/bin/ffmpeg.exe") == "2ce797a0f88d7f067180338fb227f7b1928ea727bd9a4d7a1d022f7c52af71a3",
            "Use the bundled Windows x64 FFmpeg executable.");
    return exe;
}

std::string local_path(const fs::path& path) {
    const auto s = utf8(fs::absolute(path).lexically_normal().generic_wstring());
    const bool drive = s.size() > 3 && s[1] == ':' && s[2] == '/' &&
        ((s[0] >= 'A' && s[0] <= 'Z') || (s[0] >= 'a' && s[0] <= 'z'));
    require(drive && s.find_first_of(":\";{}<>|?*", 2) == std::string::npos &&
            std::none_of(s.begin(), s.end(), [](unsigned char c) { return c < 32; }),
            "Use a local drive path without quotes, semicolons or braces.");
    return s;
}

std::string nonce() {
    std::array<UCHAR, 24> bytes{};
    require(BCryptGenRandom(nullptr, bytes.data(), static_cast<ULONG>(bytes.size()),
                            BCRYPT_USE_SYSTEM_PREFERRED_RNG) >= 0, "Cannot create a recording token.");
    std::string token;
    constexpr char hex[] = "0123456789abcdef";
    for (auto b : bytes) {
        token += hex[b >> 4];
        token += hex[b & 15];
    }
    return token;
}

// RFC 6455 requires SHA-1 for the challenge response.
std::string accept_key(const std::string& key) {
    std::string challenge = key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";
    BCRYPT_ALG_HANDLE alg = nullptr;
    BCRYPT_HASH_HANDLE hash = nullptr;
    BYTE digest[20]{};
    const bool hashed =
        BCryptOpenAlgorithmProvider(&alg, BCRYPT_SHA1_ALGORITHM, nullptr, 0) >= 0 &&
        BCryptCreateHash(alg, &hash, nullptr, 0, nullptr, 0, 0) >= 0 &&
        BCryptHashData(hash, reinterpret_cast<PUCHAR>(challenge.data()),
                       static_cast<ULONG>(challenge.size()), 0) >= 0 &&
        BCryptFinishHash(hash, digest, sizeof(digest), 0) >= 0;
    if (hash) BCryptDestroyHash(hash);
    if (alg) BCryptCloseAlgorithmProvider(alg, 0);
    char encoded[32]{};
    DWORD length = sizeof(encoded);
    require(hashed && CryptBinaryToStringA(digest, sizeof(digest),
            CRYPT_STRING_BASE64 | CRYPT_STRING_NOCRLF, encoded, &length),
            "Cannot compute the replay connection handshake.");
    return encoded;
}

struct Winsock {
    Winsock() {
        WSADATA data{};
        require(WSAStartup(MAKEWORD(2, 2), &data) == 0, "WinSock startup failed.");
    }
    ~Winsock() { WSACleanup(); }
};

struct Socket {
    SOCKET fd;
    explicit Socket(SOCKET value) : fd(value) {}
    Socket(const Socket&) = delete;
    Socket& operator=(const Socket&) = delete;
    ~Socket() { close(); }
    void close() {
        if (fd != INVALID_SOCKET) closesocket(std::exchange(fd, INVALID_SOCKET));
    }
    void nonblocking() const {
        u_long enabled = 1;
        require(ioctlsocket(fd, FIONBIO, &enabled) == 0, "Cannot configure replay socket.");
    }
};

struct ConnectionError : std::runtime_error {
    using std::runtime_error::runtime_error;
};

void wait_for(SOCKET fd, bool writing, Clock::time_point deadline, const Check& check) {
    for (;;) {
        check();
        if (Clock::now() >= deadline) throw ConnectionError("Timed out waiting for the replay recorder.");
        fd_set ready;
        FD_ZERO(&ready);
        FD_SET(fd, &ready);
        timeval timeout{0, 100000};
        const int n = select(0, writing ? nullptr : &ready, writing ? &ready : nullptr, nullptr, &timeout);
        if (n > 0) return;
        if (n == SOCKET_ERROR) throw ConnectionError("Cannot poll the replay recorder.");
    }
}

std::string lower(std::string s) {
    for (auto& c : s) if (c >= 'A' && c <= 'Z') c = static_cast<char>(c + ('a' - 'A'));
    return s;
}

std::string trim(const std::string& s) {
    const auto start = s.find_first_not_of(" \t");
    if (start == std::string::npos) return {};
    return s.substr(start, s.find_last_not_of(" \t") - start + 1);
}

bool upgrade_token(const std::string& value) {
    std::size_t start = 0;
    for (;;) {
        const auto comma = value.find(',', start);
        if (lower(trim(value.substr(start, comma - start))) == "upgrade") return true;
        if (comma == std::string::npos) return false;
        start = comma + 1;
    }
}

class Recorder {
    Socket listener{INVALID_SOCKET}, peer{INVALID_SOCKET};
    const Check& check;
    std::string host, path;
    std::array<char, 8192> buffer{};
    std::size_t offset = 0, available = 0;

    std::uint8_t read_byte(Clock::time_point deadline) {
        while (offset == available) {
            wait_for(peer.fd, false, deadline, check);
            const int n = recv(peer.fd, buffer.data(), static_cast<int>(buffer.size()), 0);
            if (n == SOCKET_ERROR && WSAGetLastError() == WSAEWOULDBLOCK) continue;
            if (n <= 0) throw ConnectionError("The replay recorder disconnected.");
            available = static_cast<std::size_t>(n);
            offset = 0;
        }
        return static_cast<std::uint8_t>(buffer[offset++]);
    }

    void write_bytes(const std::string& data) {
        const auto deadline = Clock::now() + 5s;
        for (std::size_t pos = 0; pos < data.size();) {
            wait_for(peer.fd, true, deadline, check);
            const int n = send(peer.fd, data.data() + pos, static_cast<int>(data.size() - pos), 0);
            if (n == SOCKET_ERROR && WSAGetLastError() == WSAEWOULDBLOCK) continue;
            if (n <= 0) throw ConnectionError("Cannot send to the replay recorder.");
            pos += static_cast<std::size_t>(n);
        }
    }

    bool handshake(Clock::time_point deadline) {
        std::string http;
        while (http.size() < 16384) {
            http += static_cast<char>(read_byte(deadline));
            if (http.size() >= 4 && http.compare(http.size() - 4, 4, "\r\n\r\n") == 0) break;
        }
        const auto first = http.find("\r\n");
        if (http.size() >= 16384 || http.find('\0') != std::string::npos ||
            http.substr(0, first) != "GET " + path + " HTTP/1.1") return false;
        std::map<std::string, std::string> fields;
        for (std::size_t pos = first + 2; pos < http.size() - 2;) {
            const auto end = http.find("\r\n", pos);
            const auto colon = http.find(':', pos);
            if (colon >= end || colon == pos) return false;
            const auto name = lower(http.substr(pos, colon - pos));
            const auto value = trim(http.substr(colon + 1, end - colon - 1));
            if (!fields.emplace(name, value).second) return false;
            pos = end + 2;
        }
        const auto& key = fields["sec-websocket-key"];
        BYTE raw[16]{};
        DWORD size = sizeof(raw);
        if (fields["host"] != host || lower(fields["upgrade"]) != "websocket" ||
            !upgrade_token(fields["connection"]) || fields["sec-websocket-version"] != "13" ||
            key.size() != 24 || key.substr(22) != "==" ||
            !CryptStringToBinaryA(key.c_str(), 24, CRYPT_STRING_BASE64, raw, &size, nullptr, nullptr) ||
            size != sizeof(raw)) return false;
        write_bytes("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                    "Sec-WebSocket-Accept: " + accept_key(key) + "\r\n\r\n");
        return true;
    }

public:
    explicit Recorder(const Check& poll) : check(poll), path("/" + nonce()) {
        listener.fd = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
        BOOL exclusive = TRUE;
        sockaddr_in addr{};
        addr.sin_family = AF_INET;
        addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        int size = sizeof(addr);
        require(listener.fd != INVALID_SOCKET &&
                setsockopt(listener.fd, SOL_SOCKET, SO_EXCLUSIVEADDRUSE,
                           reinterpret_cast<const char*>(&exclusive), sizeof(exclusive)) == 0 &&
                bind(listener.fd, reinterpret_cast<const sockaddr*>(&addr), sizeof(addr)) == 0 &&
                listen(listener.fd, 4) == 0 &&
                getsockname(listener.fd, reinterpret_cast<sockaddr*>(&addr), &size) == 0,
                "Cannot open the local replay connection.");
        listener.nonblocking();
        host = "127.0.0.1:" + std::to_string(ntohs(addr.sin_port));
    }

    std::string url() const { return "ws://" + host + path; }

    void connect() {
        const auto deadline = Clock::now() + 180s;
        while (Clock::now() < deadline) {
            wait_for(listener.fd, false, deadline, check);
            sockaddr_in addr{};
            int size = sizeof(addr);
            peer.fd = accept(listener.fd, reinterpret_cast<sockaddr*>(&addr), &size);
            if (peer.fd == INVALID_SOCKET) {
                if (WSAGetLastError() == WSAEWOULDBLOCK) continue;
                throw ConnectionError("Cannot accept the replay connection.");
            }
            peer.nonblocking();
            offset = available = 0;
            try {
                if (addr.sin_addr.s_addr == htonl(INADDR_LOOPBACK) &&
                    handshake(std::min(deadline, Clock::now() + 4s))) {
                    listener.close();
                    return;
                }
            } catch (const ConnectionError&) {
                // A malformed or abandoned request cannot claim this recording.
            }
            peer.close();
        }
        throw ConnectionError("No authenticated response from the replay recorder.");
    }

    Json receive(std::chrono::seconds timeout = 180s) {
        const auto deadline = Clock::now() + timeout;
        std::string message;
        bool continuing = false;
        for (;;) {
            check();
            const auto first = read_byte(deadline), second = read_byte(deadline);
            const auto op = first & 15;
            const bool final = (first & 128) != 0;
            require(!(first & 112) && (second & 128), "Invalid replay frame flags.");
            std::uint64_t count = second & 127;
            if (count >= 126) {
                const int bytes = count == 126 ? 2 : 8;
                count = 0;
                for (int i = 0; i < bytes; ++i) count = (count << 8) | read_byte(deadline);
                require(count >= (bytes == 2 ? 126u : 65536u), "Invalid replay frame length.");
            }
            require(op >= 8 ? (final && count <= 125) : count <= 1048576 - message.size(),
                    "Replay message exceeds its size limit.");
            std::array<std::uint8_t, 4> mask{};
            for (auto& b : mask) b = read_byte(deadline);
            std::string data(static_cast<std::size_t>(count), '\0');
            for (std::size_t i = 0; i < data.size(); ++i)
                data[i] = static_cast<char>(read_byte(deadline) ^ mask[i % 4]);
            if (op == 8) throw ConnectionError("The replay recorder closed before finishing.");
            if (op == 9) {
                write_bytes(std::string{static_cast<char>(0x8a), static_cast<char>(count)} + data);
                continue;
            }
            if (op == 10) continue;
            require(continuing ? op == 0 : op == 1, "Expected a text message from the replay recorder.");
            message += data;
            if (final) return Json::parse(message);
            continuing = true;
        }
    }

    void next() { write_bytes("\x81\x04next"); }

    void finish() {
        const auto result = receive(30s);
        require(result.value("type", "") == "done", result.value("message", "Replay ended unexpectedly."));
        // Normal closure. The bridge also stops its requested demo on transport loss.
        const char close_frame[] = "\x88\x02\x03\xe8";
        send(peer.fd, close_frame, 4, 0);
        shutdown(peer.fd, SD_SEND);
    }
};

struct RecordingFolder {
    fs::path root;
    bool temporary;
    explicit RecordingFolder(const Options& opt)
        : root(opt.out / (opt.keep ? "recording" : "takes-" + nonce().substr(0, 16))),
          temporary(!opt.keep) {
        require(fs::create_directory(root), "The recording directory already exists.");
    }
    ~RecordingFolder() {
        if (temporary) {
            std::error_code ignored;
            fs::remove_all(root, ignored);
        }
    }
};

Json bridge_jobs(const fs::path& root, const Json& jobs) {
    Json result = Json::array();
    std::set<std::string> keys;
    require(jobs.is_array() && !jobs.empty(), "No views to record.");
    for (const auto& job : jobs) {
        const auto key = job.at("key").get<std::string>();
        require(!key.empty() && key.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-_") ==
                std::string::npos && keys.insert(key).second, "Invalid or duplicate recording key.");
        Json ids = Json::array();
        for (const auto& enemy : job.at("enemies")) ids.push_back(enemy.at("steamid"));
        result.push_back(Json{{"pov", job.at("viewer").at("steamid")}, {"start", job.at("start")},
                              {"end", job.at("end")}, {"output", local_path(root / key)},
                              {"enemies", std::move(ids)}});
    }
    return result;
}

bool can_overlap(const fs::path& take, const Json& job, const Json& next) {
    // The next view may last longer. Reserve space for at least one comparable
    // raw recording and leave room for the export and normal disk activity.
    constexpr std::uintmax_t reserve = 12ull << 30;
    std::uintmax_t bytes = 0;
    try {
        for (const auto& layer : fs::directory_iterator(take)) {
            if (!ordinary_directory(layer.path())) continue;
            bytes += fs::file_size(layer.path() / L"video.mkv");
        }
        const auto free = fs::space(take).available;
        if (!bytes || free <= reserve) return false;
        const auto ticks = [](const Json& j) {
            return std::max(1.0, j.at("end").get<double>() - j.at("start").get<double>());
        };
        return static_cast<double>(free - reserve) >=
            static_cast<double>(bytes) * std::max(1.0, ticks(next) / ticks(job));
    } catch (const fs::filesystem_error&) {
        return false;
    }
}

void remove_layers(const fs::path& take) {
    for (const auto& layer : fs::directory_iterator(take)) {
        if (ordinary_directory(layer.path())) fs::remove(layer.path() / L"video.mkv");
    }
}
} // namespace

void record(const Options& opt, const Json& plan, const fs::path& game,
            const fs::path& steam, const Save& save) {
    check_player();
    const auto exe = renderer(opt);
    const auto& jobs = plan.at("jobs");
    Winsock runtime;
    RecordingFolder folder(opt);
    // Destruction order on any failure: close the bridge, join the outstanding
    // export, then release the temporary files that export was reading.
    std::future<void> pending;
    const Check check = [&] {
        require(!opt.cancelled(), "Stopped");
        if (pending.valid() && pending.wait_for(0s) == std::future_status::ready) pending.get();
    };
    const auto join = [&] {
        while (pending.valid() && pending.wait_for(100ms) != std::future_status::ready) check();
        if (pending.valid()) pending.get();
        check();
    };
    Recorder socket(check);
    const Json bridge{{"demo", local_path(opt.demo)}, {"url", socket.url()}, {"fps", 64},
                      {"quit", true}, {"jobs", bridge_jobs(folder.root, jobs)}};
    const auto script = folder.root / L"session.js";
    local_path(script);
    write_text(script, "globalThis.RETROLYZE = " + bridge.dump(-1, ' ', true) + ";\n" +
                       read_text(app_dir() / L"record.js"));
    check();
    opt.log("Opening CS2 for offline replay. Keep the recording window open.");
    launch_hlae(exe, game, steam, script, opt.keep);
    socket.connect();
    for (std::size_t n = 0; n < jobs.size(); ++n) {
        const auto& job = jobs.at(n);
        const auto key = job.at("key").get<std::string>();
        const auto clip = folder.root / key;
        opt.log("View " + std::to_string(n + 1) + "/" + std::to_string(jobs.size()) + "   " + key);
        bool started = false;
        Json metadata = Json::array();
        for (;;) {
            auto message = socket.receive();
            const auto kind = message.at("type").get<std::string>();
            if (kind == "error") throw std::runtime_error(message.at("message").get<std::string>());
            if (kind == "status") {
                opt.log(message.at("message").get<std::string>());
                continue;
            }
            require(message.at("job") == n, "Unexpected recorder view.");
            if (kind == "start" && !started && !message.value("takeFolder", "").empty()) {
                started = true;
            } else if (kind == "frame" && started && message.at("index") == metadata.size()) {
                metadata.push_back(std::move(message));
            } else if (kind == "end" && started && message.at("frames") == metadata.size()) {
                require(!metadata.empty(), "The recorder returned no frames.");
                break;
            } else {
                throw std::runtime_error("Out-of-order recorder message for " + key);
            }
        }
        const auto take = completed_take(clip, check);
        if (opt.keep) write_text(clip / L"frames.json", metadata.dump());
        join();
        const bool overlap = n + 1 < jobs.size() && can_overlap(take, job, jobs.at(n + 1));
        auto process = [&, n, take, clip, metadata = std::move(metadata)] {
            save(take, jobs.at(n), metadata);
            if (!opt.keep) {
                validate_take(take, clip);
                remove_layers(take);
            }
        };
        if (overlap) {
            pending = std::async(std::launch::async, std::move(process));
        } else {
            if (n + 1 < jobs.size()) opt.log("Processing this view before the next recording to conserve disk space.");
            process();
        }
        check();
        socket.next();
    }
    join();
    socket.finish();
    check();
}
} // namespace rc
