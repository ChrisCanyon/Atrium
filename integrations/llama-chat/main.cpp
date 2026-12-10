// JSONL adapter to pinned llama.cpp chat and vocabulary APIs.
#include "chat.h"
#include "completion_guard.h"
#include "common.h"
#include "llama.h"
#include "nlohmann/json.hpp"

#include <cstdio>
#include <iostream>
#include <map>
#include <memory>
#include <stdexcept>
#include <string>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

using json = nlohmann::ordered_json;

static common_chat_templates_inputs inputs_from(const json & request) {
    common_chat_templates_inputs inputs;
    json normalized = request;
    if (request.contains("tool_choice") && request["tool_choice"].is_object()) {
        const auto & choice = request["tool_choice"];
        if (choice.value("type", std::string()) != "function") throw std::runtime_error("Invalid named tool_choice");
        const auto name = choice.at("function").at("name").get<std::string>();
        normalized["tools"] = json::array();
        for (const auto & tool : request.value("tools", json::array()))
            if (tool.at("function").at("name") == name) normalized["tools"].push_back(tool);
        if (normalized["tools"].size() != 1) throw std::runtime_error("Named tool_choice must select one declared function");
        normalized["tool_choice"] = "required";
    }
    inputs.messages = common_chat_msgs_parse_oaicompat(common_json::parse(request.at("messages").dump()));
    if (normalized.contains("tools"))
        inputs.tools = common_chat_tools_parse_oaicompat(common_json::parse(normalized["tools"].dump()));
    inputs.enable_thinking = request.value("enable_thinking", true);
    inputs.reasoning_format = COMMON_REASONING_FORMAT_DEEPSEEK;
    inputs.parallel_tool_calls = request.value("parallel_tool_calls", true);
    if (normalized.contains("tool_choice") && normalized["tool_choice"].is_string())
        inputs.tool_choice = common_chat_tool_choice_parse_oaicompat(normalized["tool_choice"].get<std::string>());
    if (request.contains("chat_template_kwargs"))
        for (const auto & item : request["chat_template_kwargs"].items())
            inputs.chat_template_kwargs[item.key()] = item.value().dump();
    return inputs;
}

int main(int argc, char ** argv) {
    if (argc != 2) {
        std::cerr << "usage: atrium-llama-chat model.gguf\n";
        return 2;
    }
#ifdef _WIN32
    _setmode(_fileno(stdin), _O_BINARY);
    _setmode(_fileno(stdout), _O_BINARY);
#endif
    llama_model_params options = llama_model_default_params();
    options.vocab_only = true;
    options.n_gpu_layers = 0;
    std::unique_ptr<llama_model, decltype(&llama_model_free)> model(
        llama_model_load_from_file(argv[1], options), llama_model_free);
    if (!model) return 1;
    const auto * vocab = llama_model_get_vocab(model.get());
    std::vector<llama_token> eog_tokens;
    for (llama_token token=0;token<llama_vocab_n_tokens(vocab);++token)
        if (llama_vocab_is_eog(vocab,token)) eog_tokens.push_back(token);
    auto templates = common_chat_templates_init(model.get(), "");
    std::map<std::string, std::unique_ptr<common_chat_session>> sessions;
    unsigned long long sequence = 0;
    std::map<std::string, json> requests;
    std::map<std::string, std::string> outputs;
    std::string line;
    while (std::getline(std::cin, line)) {
        json response;
        try {
            if (line.size() > 16 * 1024 * 1024) throw std::runtime_error("Request exceeds 16 MiB");
            const auto request = json::parse(line);
            if (request.value("protocol", 0) != 1) throw std::runtime_error("Unsupported protocol version");
            const auto operation = request.at("operation").get<std::string>();
            if (operation == "capabilities") {
                response = {{"protocol", 1}, {"dependency_commit", ATRIUM_LLAMA_COMMIT},
                    {"operations", {"prepare", "feed", "parse", "tokenize", "forget"}},
                    {"vocabulary_only", true}, {"model_evaluation", false}, {"max_contexts", 8}, {"strict_completion", true}, {"eog_tokens", eog_tokens}, {"schema_dialect", "draft7"}};
            } else if (operation == "tokenize") {
                response = {{"tokens", common_tokenize(vocab, request.at("text").get<std::string>(),
                    false, request.value("parse_special", false))}};
            } else if (operation == "prepare") {
                if (sessions.size() >= 8) throw std::runtime_error("Release a parser context before preparing another");
                auto session = std::make_unique<common_chat_session>(templates.get(), vocab, inputs_from(request.at("request")));
                const auto id = std::to_string(++sequence);
                response = {{"context", id}, {"prompt", session->prompt()},
                    {"tokens", common_tokenize(vocab, session->prompt(), false, true)},
                    {"generation_prompt", session->generation_prompt()},
                    {"format", common_chat_format_name(session->format())},
                    {"additional_stops", session->additional_stops()},
                    {"thinking_start", session->thinking_start_tag()},
                    {"thinking_ends", session->thinking_end_tags()}};
                auto without_generation = inputs_from(request.at("request"));
                without_generation.add_generation_prompt = false;
                common_chat_session prefix(templates.get(), vocab, without_generation);
                const auto prefix_tokens = common_tokenize(vocab, prefix.prompt(), false, true);
                const auto full_tokens = response.at("tokens").get<std::vector<llama_token>>();
                size_t shared = 0;
                while (shared < prefix_tokens.size() && shared < full_tokens.size() &&
                       prefix_tokens[shared] == full_tokens[shared]) ++shared;
                response["gen_prompt_begin"] = shared;
                requests.emplace(id, request.at("request"));
                outputs.emplace(id, "");
                sessions.emplace(id, std::move(session));
            } else if (operation == "parse" || operation == "feed") {
                const auto id = request.at("context").get<std::string>();
                const auto found = sessions.find(id);
                if (found == sessions.end()) throw std::runtime_error("Unknown or completed parser context");
                try {
                    const auto output = request.value("output", std::string());
                    if (outputs.at(id).size()+output.size()>16*1024*1024)
                        throw std::runtime_error("Accumulated model output exceeds 16 MiB");
                    outputs.at(id) += output;
                    const auto chunk = common_chat_input(output);
                    const auto & message = operation == "feed" ? found->second->feed(chunk) : found->second->finish(chunk);
                    response = {{"message", json::parse(message.to_json_oaicompat().dump())}};
                    if (operation == "parse" && !found->second->parser().empty()) {
                        // Upstream's ordinary chat parser deliberately uses LENIENT.
                        // Ask its same PEG parser for strict completion as well.
                        common_peg_parse_context strict(found->second->generation_prompt() + outputs.at(id));
                        const auto result = found->second->parser().parse(strict);
                        response["strict"] = {{"success", result.success()},
                            {"consumed_bytes", result.end}, {"total_bytes", strict.input.size()},
                            {"unconsumed_non_whitespace", strict.input.find_first_not_of(" \r\n\t", result.end) != std::string::npos}};
                    }
                } catch (...) {
                    requests.erase(id);
                    outputs.erase(id);
                    sessions.erase(found);
                    throw;
                }
                if (operation == "parse") {
                    const auto original = requests.at(id);
                    requests.erase(id); outputs.erase(id); sessions.erase(found);
                    if (request.value("validate", true))
                        atrium::validate_completion(vocab, original, response.at("message"),
                            response.value("strict", json::object()), request.value("finish_reason", std::string("stop")));
                }
            } else if (operation == "forget") {
                const auto id = request.at("context").get<std::string>();
                requests.erase(id);
                outputs.erase(id);
                response = {{"released", sessions.erase(id) != 0}};
            } else throw std::runtime_error("Unknown operation");
        } catch (const std::exception & error) {
            response = {{"error", error.what()}};
        }
        std::cout << response.dump(-1, ' ', false, json::error_handler_t::replace) << '\n' << std::flush;
    }
}
