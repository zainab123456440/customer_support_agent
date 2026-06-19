# app/agent/agent.py
from typing import AsyncGenerator, Dict, Any, Optional, List
import logging
import json

from ..services.llm import llm_service
from .prompts import SYSTEM_PROMPT
from .tools import AVAILABLE_TOOLS, get_order_details, search_knowledge_base, create_refund

logger = logging.getLogger("Shopify.agent")

MAX_TOOL_ROUNDS = 5


class SupportAgent:
    def __init__(self):
        self.tools_map = {
            "get_order_details": get_order_details,
            "search_knowledge_base": search_knowledge_base,
            "create_refund": create_refund,
        }

    def _build_messages(
        self,
        message: str,
        customer_id: Optional[str],
        order_id: Optional[str],
    ) -> List[Dict]:
        context_parts = []
        if customer_id:
            context_parts.append(f"Customer ID: {customer_id}")
        if order_id:
            context_parts.append(f"Order ID: {order_id}")

        system_content = SYSTEM_PROMPT
        if context_parts:
            system_content += "\n\n[Session context]\n" + "\n".join(context_parts)

        return [
            {"role": "system", "content": system_content},
            {"role": "user",   "content": message},
        ]

    async def _execute_tool(self, tool_name: str, tool_input: Dict) -> str:
        tool_fn = self.tools_map.get(tool_name)
        if not tool_fn:
            logger.warning(f"Unknown tool requested: {tool_name}")
            return json.dumps({"error": f"Tool '{tool_name}' not found."})

        try:
            logger.info(f"🔧 Executing tool: {tool_name} | input: {tool_input}")
            result = await tool_fn(**tool_input)
            return result if isinstance(result, str) else json.dumps(result)
        except Exception as e:
            logger.error(f"Tool '{tool_name}' raised an error: {e}", exc_info=True)
            return json.dumps({"error": str(e)})

    async def handle_message(
        self,
        message: str,
        session_id: str,
        customer_id: Optional[str] = None,
        order_id: Optional[str] = None,
    ) -> Dict:
        messages = self._build_messages(message, customer_id, order_id)

        for round_num in range(MAX_TOOL_ROUNDS):
            response = await llm_service.generate(messages, tools=AVAILABLE_TOOLS)

            # --- OpenAI response parsing ---
            # response is the raw OpenAI response object
            choice = response.choices[0]
            finish_reason = choice.finish_reason
            assistant_message = choice.message

            # --- No tool calls → done ---
            if finish_reason != "tool_calls" or not assistant_message.tool_calls:
                logger.info(f"✅ Agent done after {round_num + 1} round(s)")
                return {
                    "response":    assistant_message.content or "",
                    "session_id":  session_id,
                    "customer_id": customer_id,
                }

            # --- Append assistant message with tool_calls to history ---
            messages.append(assistant_message)  # OpenAI expects the raw message object

            # --- Execute each tool call ---
            for tool_call in assistant_message.tool_calls:
                tool_name  = tool_call.function.name
                tool_input = json.loads(tool_call.function.arguments)
                tool_id    = tool_call.id

                result_str = await self._execute_tool(tool_name, tool_input)

                # Append tool result — OpenAI format
                messages.append({
                    "role":         "tool",
                    "tool_call_id": tool_id,
                    "content":      result_str,
                })

        logger.warning(f"⚠️  Reached MAX_TOOL_ROUNDS ({MAX_TOOL_ROUNDS}) for session {session_id}")
        return {
            "response":    "I'm having trouble looking that up right now. Please try again.",
            "session_id":  session_id,
            "customer_id": customer_id,
        }

    async def stream_response(
        self,
        message: str,
        session_id: str,
        customer_id: Optional[str] = None,
        order_id: Optional[str] = None,
    ) -> AsyncGenerator[Dict, None]:
        messages = self._build_messages(message, customer_id, order_id)

        for round_num in range(MAX_TOOL_ROUNDS):
            # Accumulate streamed tool calls: index → {id, name, arguments}
            pending_tool_calls: Dict[int, Dict] = {}
            finish_reason = None
            assistant_content = ""

            async for event in llm_service.stream_generate(messages, tools=AVAILABLE_TOOLS):
                # event is a chunk from OpenAI stream (ChatCompletionChunk)
                choice = event.choices[0] if event.choices else None
                if not choice:
                    continue

                finish_reason = choice.finish_reason or finish_reason
                delta = choice.delta

                # --- Stream text to client ---
                if delta.content:
                    assistant_content += delta.content
                    yield {"type": "content", "content": delta.content, "session_id": session_id}

                # --- Accumulate tool call chunks ---
                if delta.tool_calls:
                    for tc_chunk in delta.tool_calls:
                        idx = tc_chunk.index
                        if idx not in pending_tool_calls:
                            pending_tool_calls[idx] = {
                                "id":        tc_chunk.id or "",
                                "name":      tc_chunk.function.name or "" if tc_chunk.function else "",
                                "arguments": "",
                            }
                        if tc_chunk.id:
                            pending_tool_calls[idx]["id"] = tc_chunk.id
                        if tc_chunk.function:
                            # ✅ fix — only set name once when first seen
                          if tc_chunk.function.name and not pending_tool_calls[idx]["name"]:
                            pending_tool_calls[idx]["name"] = tc_chunk.function.name
                            if tc_chunk.function.arguments:
                                pending_tool_calls[idx]["arguments"] += tc_chunk.function.arguments

            # --- No tool calls → streaming complete ---
            if finish_reason != "tool_calls" or not pending_tool_calls:
                logger.info(f"✅ Stream done after {round_num + 1} round(s)")
                yield {"type": "done", "session_id": session_id}
                return

            # --- Tool calls found → build assistant message and execute ---
            yield {"type": "tool_start", "session_id": session_id}

            # Append assistant message with tool_calls in OpenAI format
            tool_calls_for_history = [
                {
                    "id":       tc["id"],
                    "type":     "function",
                    "function": {
                        "name":      tc["name"],
                        "arguments": tc["arguments"],
                    },
                }
                for tc in pending_tool_calls.values()
            ]
            messages.append({
                "role":         "assistant",
                "content":      assistant_content or None,
                "tool_calls":   tool_calls_for_history,
            })

            # Execute each tool and append results
            for tc in pending_tool_calls.values():
                tool_input = json.loads(tc["arguments"]) if tc["arguments"] else {}
                result_str = await self._execute_tool(tc["name"], tool_input)

                messages.append({
                    "role":         "tool",
                    "tool_call_id": tc["id"],
                    "content":      result_str,
                })

            yield {"type": "tool_end", "session_id": session_id}

        logger.warning(f"⚠️  Stream hit MAX_TOOL_ROUNDS ({MAX_TOOL_ROUNDS}) for session {session_id}")
        yield {
            "type":       "content",
            "content":    "I'm having trouble looking that up right now. Please try again.",
            "session_id": session_id,
        }
        yield {"type": "done", "session_id": session_id}


support_agent = SupportAgent()