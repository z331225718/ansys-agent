// Workbench adaptation of impedance_calculator's isolated bridge to the
// Ansys StackUpCalcWrapper native engine.
//
// The wrapper is loaded with LoadLibraryExW from the locally installed
// Ansys Electronics Desktop.  Nothing from Ansys is redistributed here.
//
// Build (x64 Native Tools Command Prompt):
//   cl /nologo /EHsc /O2 /std:c++17 engine_bridge.cpp /Fe:impedance_engine_bridge.exe
//
// Usage:
//   impedance_engine_bridge.exe <compute|synthesize> <request.json> <response.json> [wrapper.dll]
//
// The response file is a UTF-8 JSON envelope:
//   {"ok": true, "output": "<the raw JSON string returned by Ansys>"}
// `ok` is the bool returned by StackupCalcWrapper::ComputeImpedance /
// SynthesizeWidthOrPitch; even when false, `output` may hold a diagnostic JSON.

#include <windows.h>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <sstream>
#include <string>
#include <vector>

namespace {

std::string g_last_error;
HMODULE g_module = nullptr;

LONG CALLBACK crash_probe(PEXCEPTION_POINTERS info) {
    if (info && info->ExceptionRecord) {
        auto* rec = info->ExceptionRecord;
        unsigned long long offset = 0;
        if (g_module) {
            offset = reinterpret_cast<unsigned long long>(rec->ExceptionAddress) -
                     reinterpret_cast<unsigned long long>(g_module);
        }
        std::fwprintf(stderr, L"native exception code=0x%08lx address=%p wrapper+0x%llx\n",
                      rec->ExceptionCode, rec->ExceptionAddress, offset);
        std::fflush(stderr);
    }
    return EXCEPTION_CONTINUE_SEARCH;
}

std::wstring widen(const std::string& s) {
    if (s.empty()) return {};
    int n = MultiByteToWideChar(CP_UTF8, 0, s.data(), static_cast<int>(s.size()), nullptr, 0);
    if (n <= 0) return {};
    std::wstring w(static_cast<size_t>(n), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, s.data(), static_cast<int>(s.size()), w.data(), n);
    return w;
}

std::string narrow(const std::wstring& s) {
    if (s.empty()) return {};
    int n = WideCharToMultiByte(CP_UTF8, 0, s.data(), static_cast<int>(s.size()), nullptr, 0, nullptr, nullptr);
    if (n <= 0) return {};
    std::string out(static_cast<size_t>(n), '\0');
    WideCharToMultiByte(CP_UTF8, 0, s.data(), static_cast<int>(s.size()), out.data(), n, nullptr, nullptr);
    return out;
}

std::wstring env_wide(const wchar_t* name) {
    DWORD n = GetEnvironmentVariableW(name, nullptr, 0);
    if (n == 0) return {};
    std::wstring out(n, L'\0');
    DWORD got = GetEnvironmentVariableW(name, out.data(), n);
    if (got == 0) return {};
    out.resize(got);
    return out;
}

bool file_exists(const std::wstring& path) {
    DWORD a = GetFileAttributesW(path.c_str());
    return a != INVALID_FILE_ATTRIBUTES && !(a & FILE_ATTRIBUTE_DIRECTORY);
}

std::wstring find_wrapper(const std::string& override_path) {
    if (!override_path.empty()) return widen(override_path);
    std::wstring env = env_wide(L"IMPEDANCE_CALC_WRAPPER_DLL");
    if (!env.empty()) return env;
    const wchar_t* root_vars[] = {L"ANSYSEM_ROOT261", L"ANSYSEM_ROOT252", L"ANSYSEM_ROOT251", L"ANSYSEM_ROOT242"};
    for (const wchar_t* var : root_vars) {
        std::wstring root = env_wide(var);
        if (!root.empty()) {
            std::wstring p = root + L"\\StackupCalcWrapper.dll";
            if (file_exists(p)) return p;
        }
    }
    const wchar_t* fallbacks[] = {
        L"C:\\Program Files\\ANSYS Inc\\v261\\AnsysEM\\StackupCalcWrapper.dll",
        L"C:\\Program Files\\ANSYS Inc\\v252\\AnsysEM\\StackupCalcWrapper.dll",
        L"C:\\Program Files\\ANSYS Inc\\v251\\AnsysEM\\StackupCalcWrapper.dll",
    };
    for (const wchar_t* p : fallbacks) {
        if (file_exists(p)) return p;
    }
    return L"";
}

bool read_file_bytes(const std::string& path, std::string& out) {
    std::ifstream f(widen(path), std::ios::binary);
    if (!f) return false;
    std::ostringstream ss;
    ss << f.rdbuf();
    out = ss.str();
    return true;
}

bool write_file_utf8(const std::string& path, const std::string& bytes) {
    std::ofstream f(widen(path), std::ios::binary | std::ios::trunc);
    if (!f) return false;
    f.write(bytes.data(), static_cast<std::streamsize>(bytes.size()));
    return static_cast<bool>(f);
}

std::string json_escape(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 32);
    for (unsigned char c : s) {
        switch (c) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\b': out += "\\b"; break;
            case '\f': out += "\\f"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:
                if (c < 0x20) {
                    char buf[7];
                    std::snprintf(buf, sizeof(buf), "\\u%04x", static_cast<unsigned>(c));
                    out += buf;
                } else {
                    out.push_back(static_cast<char>(c));
                }
        }
    }
    return out;
}

std::string build_envelope(bool ok, const std::string& output) {
    return std::string("{\"ok\":") + (ok ? "true" : "false") +
           ",\"output\":\"" + json_escape(output) + "\"}\n";
}

} // namespace

int wmain(int argc, wchar_t** argv) {
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX);
    if (argc < 4) {
        std::fwprintf(stderr, L"usage: impedance_engine_bridge <compute|synthesize> <request.json> <response.json> [wrapper.dll]\n");
        return 2;
    }
    std::string method = narrow(argv[1]);
    std::string request_path = narrow(argv[2]);
    std::string response_path = narrow(argv[3]);
    std::string dll_override = argc >= 5 ? narrow(argv[4]) : "";

    unsigned ord = 0;
    if (method == "compute") {
        ord = 17; // StackupCalcWrapper::ComputeImpedance
    } else if (method == "synthesize") {
        ord = 33; // StackupCalcWrapper::SynthesizeWidthOrPitch
    } else if (method == "export") {
        ord = 23; // StackupCalcWrapper::ExportStackupToFile
    } else if (method == "import") {
        ord = 28; // StackupCalcWrapper::ImportStackupFromFile
    } else {
        std::fwprintf(stderr, L"unknown method: %ls\n", argv[1]);
        return 2;
    }

    std::wstring dll = find_wrapper(dll_override);
    if (dll.empty()) {
        std::fwprintf(stderr, L"StackupCalcWrapper.dll was not found (set ANSYSEM_ROOT261 or IMPEDANCE_CALC_WRAPPER_DLL)\n");
        return 3;
    }
    if (!read_file_bytes(request_path, g_last_error)) {
        std::fwprintf(stderr, L"cannot read request file\n");
        return 3;
    }
    std::string request = g_last_error;

    // LOAD_WITH_ALTERED_SEARCH_PATH makes Ansys resolve its sibling DLLs from
    // the installed AnsysEM directory instead of copying or modifying PATH.
    HMODULE module = LoadLibraryExW(dll.c_str(), nullptr, LOAD_WITH_ALTERED_SEARCH_PATH);
    if (!module) {
        std::fwprintf(stderr, L"LoadLibraryExW failed: %lu\n", GetLastError());
        return 3;
    }
    g_module = module;
    AddVectoredExceptionHandler(1, crash_probe);

    typedef void* (*FactoryFn)();
    FactoryFn factory_fn = reinterpret_cast<FactoryFn>(GetProcAddress(module, MAKEINTRESOURCEA(19)));
    if (!factory_fn) {
        std::fwprintf(stderr, L"DllGetFactoryInterface export not found\n");
        return 4;
    }
    void* wrapper = factory_fn();
    if (!wrapper) {
        std::fwprintf(stderr, L"StackupCalcWrapper factory returned null\n");
        return 4;
    }

    typedef bool (*Fn)(void*, const std::string&, std::vector<std::string>&, std::string&);
    Fn fn = reinterpret_cast<Fn>(GetProcAddress(module, MAKEINTRESOURCEA(ord)));
    if (!fn) {
        std::fwprintf(stderr, L"required wrapper export %u not found\n", ord);
        return 4;
    }

    std::vector<std::string> diagnostics;
    std::string output;
    bool ok = false;
    // A malformed document can make the vendor parser fail fast. Python
    // validates the XML before invoking this process, so valid calls never
    // take that path.
    ok = fn(wrapper, request, diagnostics, output);

    std::string envelope = build_envelope(ok, output);
    if (!diagnostics.empty()) {
        std::string diag = "[";
        for (size_t i = 0; i < diagnostics.size(); ++i) {
            if (i) diag += ",";
            diag += "\"" + json_escape(diagnostics[i]) + "\"";
        }
        diag += "]";
        // Envelope is valid JSON; diagnostics are appended before the final }.
        envelope.resize(envelope.size() - 2); // remove both '}' and the trailing newline
        envelope += ",\"diagnostics\":" + diag + "}\n";
    }
    if (!write_file_utf8(response_path, envelope)) {
        std::fwprintf(stderr, L"cannot write response file\n");
        return 6;
    }
    return 0;
}
