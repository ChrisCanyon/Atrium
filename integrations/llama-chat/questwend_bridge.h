// Local JSONL transport only. Formatting, tokenization and parsing live upstream.
#pragma once
#include "json.hpp"
#include <algorithm>
#include <cstdlib>
#include <chrono>
#include <filesystem>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <string>
#include <vector>
#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <winsock2.h>
#include <windows.h>
#endif

namespace atrium {
using json = nlohmann::json;

class ChatBridge {
#ifdef _WIN32
    HANDLE input_ = INVALID_HANDLE_VALUE;
    HANDLE output_ = INVALID_HANDLE_VALUE;
    HANDLE process_ = INVALID_HANDLE_VALUE;
    std::mutex mutex_;
    std::string pending_;

    static void close_handle(HANDLE & handle) {
        if (handle != INVALID_HANDLE_VALUE && handle != nullptr) CloseHandle(handle);
        handle = INVALID_HANDLE_VALUE;
    }
    static std::wstring wide(const std::string & text) {
        const int size = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, text.data(), (int) text.size(), nullptr, 0);
        if (!size) throw std::runtime_error("Invalid UTF-8 child-process path");
        std::wstring result(size, L'\0');
        MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, text.data(), (int) text.size(), result.data(), size);
        return result;
    }
    static std::wstring quoted(const std::wstring & value) {
        // Windows argv quoting, with no shell or command interpolation.
        std::wstring result=L"\"";
        size_t slashes=0;
        for (const auto ch : value) {
            if (ch == L'\\') { ++slashes; continue; }
            result.append(slashes * (ch == L'"' ? 2 : 1), L'\\');
            if (ch == L'"') result.push_back(L'\\');
            result.push_back(ch); slashes=0;
        }
        result.append(slashes*2,L'\\'); result.push_back(L'"');
        return result;
    }
    void stop() {
        close_handle(input_);
        if (process_ != INVALID_HANDLE_VALUE && WaitForSingleObject(process_, 1000) == WAIT_TIMEOUT) {
            TerminateProcess(process_, 1); // only this instance's owned helper
            WaitForSingleObject(process_, 3000);
        }
        close_handle(output_); close_handle(process_);
    }
    std::string read_line() {
        const auto deadline=std::chrono::steady_clock::now()+std::chrono::seconds(30);
        while (true) {
            const auto newline=pending_.find('\n');
            if (newline != std::string::npos) {
                auto line=pending_.substr(0,newline); pending_.erase(0,newline+1); return line;
            }
            if (pending_.size()>32*1024*1024) throw std::runtime_error("Chat helper response exceeds transport limit");
            DWORD available=0;
            if (!PeekNamedPipe(output_,nullptr,0,nullptr,&available,nullptr))
                throw std::runtime_error("Chat helper exited or its pipe failed");
            if (available) {
                char bytes[65536]; DWORD count=0;
                if (!ReadFile(output_,bytes,(DWORD)std::min<size_t>(available,sizeof(bytes)),&count,nullptr) || !count)
                    throw std::runtime_error("Chat helper response pipe closed");
                pending_.append(bytes,count);
            } else {
                if (std::chrono::steady_clock::now()>deadline) throw std::runtime_error("Chat helper timed out");
                Sleep(1);
            }
        }
    }
#endif
public:
    json capabilities;
    explicit ChatBridge(const std::string & model) {
#ifdef _WIN32
        wchar_t module[32768];
        const auto size=GetModuleFileNameW(nullptr,module,32768);
        if (!size || size==32768) throw std::runtime_error("Cannot locate server executable");
        auto executable=std::filesystem::path(std::wstring(module,size)).parent_path()/L"atrium-llama-chat.exe";
        if (const char * override_path=std::getenv("QW_LLAMA_CHAT_HELPER")) executable=wide(override_path);
        SECURITY_ATTRIBUTES attributes{sizeof(SECURITY_ATTRIBUTES),nullptr,TRUE};
        HANDLE child_input=INVALID_HANDLE_VALUE, child_output=INVALID_HANDLE_VALUE, log=INVALID_HANDLE_VALUE;
        try {
            if (!CreatePipe(&child_input,&input_,&attributes,0) || !CreatePipe(&output_,&child_output,&attributes,0))
                throw std::runtime_error("Cannot create chat helper pipes");
            if (!SetHandleInformation(input_,HANDLE_FLAG_INHERIT,0) || !SetHandleInformation(output_,HANDLE_FLAG_INHERIT,0))
                throw std::runtime_error("Cannot isolate chat helper pipe inheritance");
            const auto log_path=executable.parent_path()/L"chat-helper.stderr.log";
            log=CreateFileW(log_path.c_str(),FILE_APPEND_DATA,FILE_SHARE_READ|FILE_SHARE_WRITE,&attributes,OPEN_ALWAYS,FILE_ATTRIBUTE_NORMAL,nullptr);
            if (log==INVALID_HANDLE_VALUE) throw std::runtime_error("Cannot open chat helper diagnostic log");
            STARTUPINFOW startup{}; startup.cb=sizeof(startup); startup.dwFlags=STARTF_USESTDHANDLES;
            startup.hStdInput=child_input; startup.hStdOutput=child_output; startup.hStdError=log;
            PROCESS_INFORMATION process{};
            auto command=quoted(executable.wstring())+L" "+quoted(wide(model));
            if (!CreateProcessW(executable.c_str(),command.data(),nullptr,nullptr,TRUE,CREATE_NO_WINDOW,nullptr,nullptr,&startup,&process))
                throw std::runtime_error("Cannot launch pinned chat helper");
            process_=process.hProcess; CloseHandle(process.hThread);
            close_handle(child_input); close_handle(child_output); close_handle(log);
            capabilities=request({{"operation","capabilities"}});
            if (!capabilities.value("strict_completion",false)) throw std::runtime_error("Chat helper lacks strict completion validation");
        } catch (...) {
            close_handle(child_input); close_handle(child_output); close_handle(log); stop(); throw;
        }
#else
        throw std::runtime_error("This isolated chat bridge build currently supports Windows only");
#endif
    }
    bool available() {
#ifdef _WIN32
        std::lock_guard<std::mutex> guard(mutex_);
        return process_!=INVALID_HANDLE_VALUE && WaitForSingleObject(process_,0)==WAIT_TIMEOUT;
#else
        return false;
#endif
    }
    ~ChatBridge() {
#ifdef _WIN32
        stop();
#endif
    }
    json request(json payload) {
#ifdef _WIN32
        std::lock_guard<std::mutex> guard(mutex_);
        if (process_==INVALID_HANDLE_VALUE) throw std::runtime_error("Chat helper is unavailable");
        payload["protocol"]=1;
        const auto line=payload.dump()+"\n";
        if (line.size()>16*1024*1024) throw std::runtime_error("Chat helper request exceeds 16 MiB");
        try {
            size_t offset=0;
            while (offset<line.size()) {
                DWORD written=0;
                if (!WriteFile(input_,line.data()+offset,(DWORD)std::min<size_t>(65536,line.size()-offset),&written,nullptr) || !written)
                    throw std::runtime_error("Chat helper request pipe failed");
                offset+=written;
            }
            auto response=json::parse(read_line());
            if (response.contains("error")) throw std::invalid_argument(response["error"].get<std::string>());
            return response;
        } catch (const std::invalid_argument &) { throw; }
        catch (...) { stop(); throw; }
#else
        throw std::runtime_error("Chat bridge is unavailable");
#endif
    }
};

class ChatTurn {
    ChatBridge & bridge_;
    std::string context_;
    bool active_=true;
public:
    json prepared;
    json previous=json::object();
    ChatTurn(ChatBridge & bridge, const json & request) : bridge_(bridge) {
        prepared=bridge_.request({{"operation","prepare"},{"request",request}});
        context_=prepared.at("context").get<std::string>();
    }
    ~ChatTurn() {
        if (active_) try { bridge_.request({{"operation","forget"},{"context",context_}}); } catch (...) {}
    }
    json feed(const std::string & output) {
        const auto message=bridge_.request({{"operation","feed"},{"context",context_},{"output",output}}).at("message");
        json delta=json::object();
        for (const char * key : {"content","reasoning_content"}) {
            const auto before=previous.value(key,std::string());
            const auto after=message.value(key,std::string());
            if (after.compare(0,before.size(),before)!=0) throw std::runtime_error("Upstream parser rewrote previously streamed text");
            if (after.size()>before.size()) delta[key]=after.substr(before.size());
        }
        previous=message;
        return delta; // tool calls are never emitted or dispatched before finish
    }
    json finish(const std::string & output, const std::string & reason) {
        active_=false; // parse consumes context even when completion validation fails
        return bridge_.request({{"operation","parse"},{"context",context_},{"output",output},{"finish_reason",reason}}).at("message");
    }
};
} // namespace atrium
