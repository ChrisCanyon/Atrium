// Populate llama.cpp's existing RPC cache from verified local GGUF byte ranges.
// FNV-1a and cache filenames match ggml-rpc.cpp at commit 7fe450e19.
// This tool changes storage preparation only; it does not change inference.
#define NOMINMAX
#include <windows.h>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

namespace fs = std::filesystem;

static uint64_t update_hash(const char * data, size_t size, uint64_t hash) {
    for (size_t i = 0; i < size; ++i) {
        hash ^= static_cast<unsigned char>(data[i]);
        hash *= UINT64_C(0x100000001b3);
    }
    return hash;
}

static void seed_tensor(std::ifstream & source, const fs::path & cache,
                        const std::string & name, uint64_t offset, uint64_t size, bool index_only = false) {
    if (name.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-") != std::string::npos)
        throw std::runtime_error("Unexpected tensor name in index");
    fs::path temporary = cache / (name + "." + std::to_string(GetCurrentProcessId()) + ".partial");
    source.clear();
    source.seekg(static_cast<std::streamoff>(offset));
    if (!source) throw std::runtime_error("Cannot seek model");
    std::ofstream output;
    if (!index_only) {
        output.open(temporary, std::ios::binary | std::ios::trunc);
        if (!output) throw std::runtime_error("Cannot create cache file");
    }
    std::vector<char> buffer(8 * 1024 * 1024);
    uint64_t hash = UINT64_C(0xcbf29ce484222325);
    uint64_t remaining = size;
    while (remaining) {
        size_t count = static_cast<size_t>((std::min)(remaining, static_cast<uint64_t>(buffer.size())));
        if (!source.read(buffer.data(), count)) throw std::runtime_error("Truncated source model");
        hash = update_hash(buffer.data(), count, hash);
        if (!index_only && !output.write(buffer.data(), count)) throw std::runtime_error("Cache write failed");
        remaining -= count;
    }
    if (index_only) {
        std::ostringstream key;
        key << std::hex << std::setfill('0') << std::setw(16) << hash;
        std::cout << "{\"tensor\":\"" << name << "\",\"bytes\":" << size
                  << ",\"hash\":\"" << key.str() << "\"}" << std::endl;
        return;
    }
    output.close();
    if (!output) throw std::runtime_error("Cache flush failed");
    std::ostringstream filename;
    filename << std::hex << std::setfill('0') << std::setw(16) << hash;
    fs::path destination = cache / filename.str();
    if (!MoveFileExW(temporary.c_str(), destination.c_str(), MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH))
        throw std::runtime_error("Cannot publish cache file");
    std::cout << "{\"tensor\":\"" << name << "\",\"bytes\":" << size
              << ",\"hash\":\"" << filename.str() << "\"}" << std::endl;
}

int wmain(int argc, wchar_t ** argv) {
    try {
        const bool index_only = argc == 5 && std::wstring(argv[1]) == L"--index-only";
        const int first = index_only ? 2 : 1;
        if (argc != first + 3) throw std::runtime_error("Usage: seed_rpc_cache.exe [--index-only] model.gguf tensor-index.tsv cache-directory");
        fs::path model(argv[first]), index_path(argv[first + 1]), cache(argv[first + 2]);
        std::ifstream source(model, std::ios::binary);
        std::ifstream index(index_path);
        if (!source || !index) throw std::runtime_error("Cannot open model or index");
        fs::create_directories(cache);
        const uint64_t model_size = fs::file_size(model);
        std::string line;
        while (std::getline(index, line)) {
            if (line.empty() || line[0] == '#') continue;
            std::istringstream fields(line);
            std::string name;
            uint64_t offset, size;
            if (!(fields >> name >> offset >> size) || offset > model_size || size > model_size - offset)
                throw std::runtime_error("Invalid tensor range");
            seed_tensor(source, cache, name, offset, size, index_only);
        }
        if (!index.eof()) throw std::runtime_error("Index read failed");
        return 0;
    } catch (const std::exception & error) {
        std::cerr << error.what() << std::endl;
        return 1;
    }
}
