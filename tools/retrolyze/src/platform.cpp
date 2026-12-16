#include "native.hpp"
#include <bcrypt.h>
#include <algorithm>
#include <array>
#include <fstream>
#include <map>
#include <regex>
#include <stdexcept>
#include <utility>

namespace rc {
namespace {
[[noreturn]] void error(const std::string& message) {
    throw std::runtime_error(message + " (Windows error " + std::to_string(GetLastError()) + ")");
}

std::wstring quote(const std::wstring& arg) {
    std::wstring s = L"\"";
    size_t slashes = 0;
    for (const wchar_t ch : arg) {
        if (ch == L'\\') { ++slashes; continue; }
        s.append(ch == L'"' ? 2 * slashes + 1 : slashes, L'\\');
        slashes = 0;
        s += ch;
    }
    s.append(2 * slashes, L'\\');
    return s + L'"';
}

std::wstring command(const fs::path& exe, const std::vector<std::wstring>& args) {
    std::wstring out = quote(exe.native());
    for (auto& a : args) out += L" " + quote(a);
    if (out.size() > 32766) throw std::runtime_error("The selected path is too long.");
    return out;
}

struct Attributes {
    std::vector<unsigned char> buffer;
    LPPROC_THREAD_ATTRIBUTE_LIST list = nullptr;
    Attributes() {
        SIZE_T n = 0;
        InitializeProcThreadAttributeList(nullptr, 1, 0, &n);
        buffer.resize(n);
        list = reinterpret_cast<LPPROC_THREAD_ATTRIBUTE_LIST>(buffer.data());
        if (!InitializeProcThreadAttributeList(list, 1, 0, &n)) error("Could not set pipe handles");
    }
    ~Attributes() { DeleteProcThreadAttributeList(list); }
};
} // namespace

void check_stop(const Options& opt) {
    if (opt.cancelled()) throw std::runtime_error("Cancelled");
}

std::string utf8(std::wstring s) {
    if (s.empty()) return {};
    int n = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, s.data(), int(s.size()), nullptr, 0, nullptr, nullptr);
    if (!n) error("Invalid Windows text");
    std::string out(n, '\0');
    WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, s.data(), int(s.size()), out.data(), n, nullptr, nullptr);
    return out;
}
std::wstring wide(std::string s) {
    if (s.empty()) return {};
    int n = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, s.data(), int(s.size()), nullptr, 0);
    if (!n) error("Invalid UTF-8");
    std::wstring out(n, L'\0');
    MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, s.data(), int(s.size()), out.data(), n);
    return out;
}
fs::path app_dir() {
    std::wstring name(32768, L'\0');
    auto n = GetModuleFileNameW(nullptr, name.data(), DWORD(name.size()));
    if (!n || n >= name.size()) error("Cannot locate the application");
    name.resize(n);
    return fs::path(name).parent_path();
}
std::string normalized(const fs::path& file) {
    return fs::weakly_canonical(fs::absolute(file)).generic_u8string();
}
std::string read_text(const fs::path& file) {
    std::ifstream f(file, std::ios::binary | std::ios::ate);
    if (!f) throw std::runtime_error("Cannot open " + file.u8string());
    auto n = f.tellg();
    if (n < 0 || n > std::streamoff(1) << 30) throw std::runtime_error("Invalid file size");
    f.seekg(0);
    std::string text(static_cast<size_t>(n), '\0');
    if (!f.read(text.data(), n)) throw std::runtime_error("Read error in " + file.u8string());
    return text;
}
void write_text(const fs::path& file, const std::string& text) {
    std::ofstream f(file, std::ios::binary);
    f.write(text.data(), text.size());
    f.close();
    if (!f) throw std::runtime_error("Write error in " + file.u8string());
}
std::string sha256(const fs::path& file) {
    std::ifstream f(file, std::ios::binary);
    if (!f) throw std::runtime_error("Missing " + file.u8string());
    struct Hash {
        BCRYPT_ALG_HANDLE alg = nullptr;
        BCRYPT_HASH_HANDLE h = nullptr;
        ~Hash() {
            if (h) BCryptDestroyHash(h);
            if (alg) BCryptCloseAlgorithmProvider(alg, 0);
        }
    } hash;
    if (BCryptOpenAlgorithmProvider(&hash.alg, BCRYPT_SHA256_ALGORITHM, nullptr, 0)
        || BCryptCreateHash(hash.alg, &hash.h, nullptr, 0, nullptr, 0, 0)) error("SHA-256 unavailable");
    std::array<unsigned char, 65536> data;
    while (f.read(reinterpret_cast<char*>(data.data()), data.size()) || f.gcount()) {
        if (BCryptHashData(hash.h, data.data(), ULONG(f.gcount()), 0)) error("SHA-256 error");
    }
    if (f.bad() || BCryptFinishHash(hash.h, data.data(), 32, 0)) error("Verification failed");
    std::string out;
    constexpr char hex[] = "0123456789abcdef";
    for (size_t i = 0; i < 32; ++i) { out += hex[data[i] >> 4]; out += hex[data[i] & 15]; }
    return out;
}

Pipe::Pipe(const fs::path& exe, const std::vector<std::wstring>& args) : name_(exe.filename().u8string()) {
    SECURITY_ATTRIBUTES sa{sizeof(sa), nullptr, TRUE};
    Handle sink(CreateFileW(L"NUL", GENERIC_READ|GENERIC_WRITE, FILE_SHARE_READ|FILE_SHARE_WRITE,
                            &sa, OPEN_EXISTING, 0, nullptr)), writer;
    if (sink.h == INVALID_HANDLE_VALUE || !CreatePipe(&output_.h, &writer.h, &sa, 1048576))
        error("Cannot open output pipe");
    // Without an explicit handle list sibling decoder processes can hold each other's pipes open.
    HANDLE handles[] = {writer.h, sink.h};
    Attributes attrs;
    if (!UpdateProcThreadAttribute(attrs.list, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                                   handles, sizeof(handles), nullptr, nullptr)) error("Cannot isolate pipes");
    STARTUPINFOEXW si{};
    si.StartupInfo.cb = sizeof(si);
    si.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
    si.StartupInfo.hStdOutput = writer.h;
    si.StartupInfo.hStdInput = si.StartupInfo.hStdError = sink.h;
    si.lpAttributeList = attrs.list;
    PROCESS_INFORMATION pi{};
    auto line = command(exe, args);
    if (!CreateProcessW(exe.c_str(), line.data(), nullptr, nullptr, TRUE,
                        CREATE_NO_WINDOW|EXTENDED_STARTUPINFO_PRESENT, nullptr,
                        exe.parent_path().c_str(), &si.StartupInfo, &pi)) error("Cannot run " + name_);
    process_.h = pi.hProcess;
    CloseHandle(pi.hThread);
}
Pipe::~Pipe() {
    stop();
}
void Pipe::stop() {
    if (process_.h && WaitForSingleObject(process_.h, 0) == WAIT_TIMEOUT)
        TerminateProcess(process_.h, 1);
}
DWORD Pipe::read(void* buffer, DWORD n) {
    DWORD got = 0;
    if (!ReadFile(output_.h, buffer, n, &got, nullptr) && GetLastError() != ERROR_BROKEN_PIPE)
        error("Read error from " + name_);
    return got;
}
void Pipe::finish() {
    DWORD code = 0;
    if (WaitForSingleObject(process_.h, 15000) != WAIT_OBJECT_0 || !GetExitCodeProcess(process_.h, &code) || code)
        throw std::runtime_error(name_ + " failed. Check file integrity and replay compatibility. Exit code " +
                                 std::to_string(code));
}

std::string run_parser(const Options& opt, const std::vector<std::wstring>& params) {
    check_stop(opt);
    auto root = app_dir() / "parser";
    std::vector<std::wstring> args{(root / "parser.cjs").native()};
    args.insert(args.end(), params.begin(), params.end());
    Pipe reader(root / "node.exe", args);
    std::array<char, 65536> buffer;
    std::string result;
    while (auto n = reader.read(buffer.data(), DWORD(buffer.size()))) {
        check_stop(opt);
        result.append(buffer.data(), n);
    }
    reader.finish();
    return result;
}

fs::path steam_path() {
    wchar_t s[32768]{};
    DWORD n = sizeof(s);
    if (!RegGetValueW(HKEY_CURRENT_USER, L"Software\\Valve\\Steam", L"SteamPath",
                      RRF_RT_REG_SZ, nullptr, s, &n)) return fs::path(s).make_preferred();
    return LR"(C:\Program Files (x86)\Steam)";
}
fs::path find_game() {
    auto steam = steam_path();
    std::vector<fs::path> libs{steam};
    auto vdf = steam / "steamapps/libraryfolders.vdf";
    if (fs::is_regular_file(vdf)) {
        auto text = read_text(vdf);
        const std::regex pattern(R"vdf("path"\s*"([^"]+)")vdf");
        for (std::sregex_iterator i(text.begin(), text.end(), pattern), end; i != end; ++i) {
            auto path = (*i)[1].str();
            for (auto j = path.find("\\\\"); j != std::string::npos; j = path.find("\\\\", j+1))
                path.erase(j, 1);
            libs.emplace_back(wide(path));
        }
    }
    for (auto& dir : libs) {
        auto game = dir / L"steamapps/common/Counter-Strike Global Offensive/game/bin/win64/cs2.exe";
        if (fs::is_regular_file(game)) return fs::canonical(game);
    }
    throw std::runtime_error("CS2 was not found in the Steam libraries.");
}

void launch_hlae(const fs::path& exe, const fs::path& game, const fs::path& steam,
                 const fs::path& script, bool debug) {
    auto dir = exe.parent_path();
    std::wstring flags = L"-steam -insecure -sw -w 1280 -h 720 -novid -nojoy -afxDisableSteamStorage";
    if (debug) flags += L" -condebug";
    auto path = script.generic_wstring();
    if (path.find_first_of(L"\";{}\r\n") != std::wstring::npos) throw std::runtime_error("Invalid recording path");
    flags += L" +mirv_script_load \"" + path + L"\"";
    auto line = command(exe, {L"-customLoader", L"-noConfig", L"-noGui", L"-autoStart",
            L"-hookDllPath", (dir / L"x64/AfxHookSource2.dll").native(),
            L"-programPath", game.native(), L"-cmdLine", flags});
    auto cmp = [](const std::wstring& a, const std::wstring& b) { return _wcsicmp(a.c_str(), b.c_str()) < 0; };
    std::map<std::wstring, std::wstring, decltype(cmp)> env(cmp);
    auto source = GetEnvironmentStringsW();
    if (!source) error("Cannot read Steam runtime environment");
    for (auto p = source; *p; p += wcslen(p) + 1) {
        std::wstring entry = p;
        auto i = entry.find(L'=',1);
        if (i != std::wstring::npos) env[entry.substr(0,i)] = entry.substr(i+1);
    }
    FreeEnvironmentStringsW(source);
    env[L"SteamPath"] = steam.native();
    env[L"SteamClientLaunch"] = L"1";
    for (auto k : {L"SteamAppId",L"SteamGameId",L"SteamOverlayGameId"}) env[k] = L"730";
    std::wstring block;
    for (auto& pair : env) block += pair.first + L"=" + pair.second + L'\0';
    block += L'\0';
    STARTUPINFOW si{}; si.cb = sizeof(si);
    PROCESS_INFORMATION pi{};
    if (!CreateProcessW(exe.c_str(), line.data(), nullptr, nullptr, FALSE, CREATE_UNICODE_ENVIRONMENT,
                        block.data(), dir.c_str(), &si, &pi)) error("Could not start the offline recorder");
    Handle proc(pi.hProcess), thread(pi.hThread);
    DWORD status = 0;
    if (WaitForSingleObject(proc.h, 90000) != WAIT_OBJECT_0 || !GetExitCodeProcess(proc.h,&status) || status)
        throw std::runtime_error("The offline recorder did not start successfully.");
}
} // namespace rc
