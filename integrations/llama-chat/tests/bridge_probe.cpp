#include "questwend_bridge.h"
#include <iostream>

int main(int argc, char ** argv) {
    using atrium::json;
    if (argc!=2) return 2;
    try {
        atrium::ChatBridge bridge(argv[1]);
        json tool={{"type","function"},{"function",{{"name","write"},{"parameters",{
            {"type","object"},{"properties",{{"path",{{"type","string"}}}}},{"required",{"path"}}}}}}};
        json request={{"messages",json::array({{{"role","user"},{"content","Write a file."}}})},
            {"tools",json::array({tool})},{"enable_thinking",true}};
        const std::string output="Working.</think>\n<tool_call>\n<function=write>\n<parameter=path>\nx.txt\n</parameter>\n</function>\n</tool_call>";
        atrium::ChatTurn turn(bridge,request);
        for (size_t at=0;at<output.size();at+=7) {
            const auto delta=turn.feed(output.substr(at,7));
            if (delta.contains("tool_calls")) throw std::runtime_error("Early tool dispatch");
        }
        const auto final=turn.finish("","stop");
        if (final.at("tool_calls").size()!=1) throw std::runtime_error("Missing completed tool call");
        for (int i=0;i<20;++i) { atrium::ChatTurn cancelled(bridge,request); }
        {
            atrium::ChatTurn malformed(bridge,request);
            try { malformed.finish(output.substr(0,output.size()-12),"stop"); return 3; }
            catch (const std::invalid_argument &) {}
        }
        if (!bridge.request({{"operation","capabilities"}}).at("strict_completion")) return 4;
        std::cout<<json{{"state","passed"},{"chunked_tools",1},{"cancelled_contexts",20},{"malformed_rejected",true}}.dump()<<"\n";
    } catch (const std::exception & error) { std::cerr<<error.what()<<"\n"; return 1; }
}
