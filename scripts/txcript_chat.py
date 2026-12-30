"""Closed Chat Completions message histories through the original txcript Simple codec.

Only ordered text, function calls and their string results are in scope. No
client configuration, roles with ambient instructions, or executable tools.
"""
import json
import math
import re
from native import require

HARNESS = "chat-completions"


def _number(text):
    number = float(text) if any(c in text for c in ".eE") else int(text)
    require(math.isfinite(number) and abs(number) <= 2**53 - 1, "unsafe JSON number")
    return number


def _call(value, unique):
    require(type(value) is dict and set(value) == {"id", "type", "function"} and
            value["type"] == "function" and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", value["id"]),
            "function identifier")
    fn = value["function"]
    require(type(fn) is dict and set(fn) == {"name", "arguments"} and
            re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", fn["name"]) and type(fn["arguments"]) is str
            and len(fn["arguments"].encode()) <= 65536, "function shape")
    args = json.loads(fn["arguments"], object_pairs_hook=unique, parse_int=_number,
                      parse_float=_number, parse_constant=_number)
    require(type(args) is dict, "function arguments")
    return dict(type="tool_use", id=value["id"], name=fn["name"], input=args)


def project(raw, unique):
    source = json.loads(raw.decode("utf8"), object_pairs_hook=unique)
    require(type(source) is dict and set(source) == {"id", "messages"} and
            type(source["id"]) is str and 0 < len(source["id"]) <= 256 and
            type(source["messages"]) is list and 1 <= len(source["messages"]) <= 4096,
            "chat history")
    messages, visible, used, pending = [], [], set(), set()
    for message in source["messages"]:
        require(type(message) is dict, "message")
        role, text = message["role"], message.get("content")
        if role == "tool":
            require(set(message) == {"role", "content", "tool_call_id"} and
                    type(text) is str and message["tool_call_id"] in pending, "unrelated result")
            pending.remove(message["tool_call_id"])
            block = dict(type="tool_result", tool_use_id=message["tool_call_id"], content=text)
            messages.append(dict(role="user", content=[block]))
            continue
        require(not pending and role in ("user", "assistant") and
                set(message) <= {"role", "content", "tool_calls"}, "unfinished or unsupported message")
        message.setdefault("content", None)
        blocks = []
        if text is not None:
            require(type(text) is str and text.strip(), "text")
            visible.append([role, text])
            blocks.append(dict(type="text", text=text))
        if "tool_calls" in message:
            calls = message["tool_calls"]
            require(role == "assistant" and type(calls) is list and 1 <= len(calls) <= 128, "calls")
            for value in calls:
                block = _call(value, unique)
                require(block["id"] not in used, "reused call")
                # Retain the source envelope independently of the Simple projection.
                value["function"]["arguments"] = block["input"]
                pending.add(block["id"])
                used.add(block["id"])
                blocks.append(block)
        require(blocks, "empty message")
        messages.append(dict(role=role, content=blocks))
    require(not pending and visible, "incomplete history")
    # Deterministic transport timestamp only. Chat message arrays supply no clock.
    simple = dict(id=source["id"], timestamp="1970-01-01T00:00:00Z", messages=messages)
    return dict(raw=json.dumps(simple, ensure_ascii=False, allow_nan=False), format="simple",
                expected=visible, calls=len(used), original=source)


# Back-project the original decoded Simple JSON, not the pre-conversion document.
# Sorting argument keys ignores JSON spelling only. Order, role, text, call IDs,
# function names, result order and the actual nested argument values must agree.
CHECK = r"""
function history(doc) {
 const out = [];
 for(const message of doc.messages) {
  const blocks = typeof message.content==='string' ? [{type:'text',text:message.content}] : message.content;
  const row = {role:message.role, content:null};
  for (const b of blocks) {
   if(b.type==='text' && row.content===null) row.content=b.text;
   else if(b.type==='tool_use' && row.role==='assistant')
    (row.tool_calls??=[]).push({type:'function',id:b.id,function:{name:b.name,arguments:b.input}});
   else if(b.type==='tool_result' && row.role==='user' && blocks.length===1)
    Object.assign(row,{role:'tool',tool_call_id:b.tool_use_id,content:b.content});
   else throw Error('unsupported recovered block');
  }
  out.push(row);
 }
 return {id:doc.id,messages:out};
}
function verifyChat(doc) {
 const source=doc.original;
 const common=tx.toCommon(doc.raw,'simple');
 const restored=history(JSON.parse(tx.fromCommon(common,'simple')));
 const direct=history(JSON.parse(tx.convert(doc.raw,'simple','simple')));
 const equal=require('node:util').isDeepStrictEqual;
 if(!equal(source,history(JSON.parse(doc.raw)))||!equal(source,restored)||!equal(source,direct)) throw Error('chat loss');
 return {messages:restored.messages.length,pairedCalls:doc.calls,historyEqual:true,toolsExecuted:0};
}
"""
