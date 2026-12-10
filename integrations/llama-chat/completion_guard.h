// Completion policy around upstream parsing; no model syntax is parsed here.
#pragma once
#include "nlohmann/json-schema.hpp"
#include "common.h"
#include "llama.h"
#include "nlohmann/json.hpp"
#include <cmath>
#include <memory>
#include <map>
#include <set>
#include <stdexcept>

namespace atrium {
using json = nlohmann::ordered_json;

inline bool has_text(const json & message) {
    return message.contains("content") && message["content"].is_string() &&
        message["content"].get<std::string>().find_first_not_of(" \r\n\t") != std::string::npos;
}

inline void validate_arguments(const llama_vocab * vocab, const json & schema,
                               const std::string & arguments) {
    (void) vocab;
    nlohmann::json_schema::json_validator validator;
    validator.set_root_schema(nlohmann::json::parse(schema.dump()));
    // The returned default-value patch is deliberately ignored. Validation
    // must not mutate arguments, invent defaults, or depend on property order.
    std::map<int,std::set<std::string>> object_keys;
    const auto parsed=nlohmann::json::parse(arguments,[&](int depth,nlohmann::json::parse_event_t event,nlohmann::json & value) {
        if (event==nlohmann::json::parse_event_t::object_start) object_keys[depth+1].clear();
        if (event==nlohmann::json::parse_event_t::key && !object_keys[depth].insert(value.get<std::string>()).second)
            throw std::runtime_error("Duplicate JSON object key in tool arguments");
        if (event==nlohmann::json::parse_event_t::object_end) object_keys.erase(depth+1);
        return true;
    });
    validator.validate(parsed);
}

inline void validate_completion(const llama_vocab * vocab, const json & request,
                                const json & message, const json & strict,
                                const std::string & finish_reason) {
    if (strict.contains("success") && (!strict["success"].get<bool>() ||
        strict.value("unconsumed_non_whitespace", strict["consumed_bytes"] != strict["total_bytes"])))
        throw std::runtime_error("Incomplete or malformed model output; no tools may be dispatched");
    const auto calls = message.value("tool_calls", json::array());
    const auto choice = request.value("tool_choice", json("auto"));
    if (choice == "none" && !calls.empty()) throw std::runtime_error("Tool call returned with tool_choice=none");
    if (!request.value("parallel_tool_calls", true) && calls.size() > 1)
        throw std::runtime_error("Parallel tool calls were disabled");
    if ((choice == "required" || choice.is_object()) && calls.empty()) throw std::runtime_error("Required tool call missing");
    for (const auto & call : calls) {
        const auto & function = call.at("function");
        const auto name = function.at("name").get<std::string>();
        if (choice.is_object() && choice.at("function").at("name") != name)
            throw std::runtime_error("Model did not call the selected function");
        bool declared = false;
        for (const auto & tool : request.value("tools", json::array())) {
            const auto & definition = tool.at("function");
            if (definition.at("name") != name) continue;
            declared = true;
            const auto arguments = function.at("arguments").get<std::string>();
            const auto parsed = json::parse(arguments);
            if (!parsed.is_object()) throw std::runtime_error("Tool arguments must be an object");
            validate_arguments(vocab, definition.value("parameters", json{{"type", "object"}}), arguments);
            break;
        }
        if (!declared) throw std::runtime_error("Model called an undeclared tool");
    }
    if (calls.empty() && !has_text(message) && finish_reason != "length")
        throw std::runtime_error("Model stopped without final text or a tool call");
}
} // namespace atrium
