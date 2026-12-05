"""
Provider-agnostic LLM Adapter for Omni ERP Leave Assistant.
Defaults to Google Gemini (google-genai) with OpenAI / OpenAI-compatible fallback.
"""
import json
from typing import Any, Callable, Dict, List, Optional
from app.config import settings


class LLMUnavailableError(Exception):
    """Raised when the configured LLM provider is unreachable or unconfigured."""


class LLMResponse:
    def __init__(self, text: str, tool_calls_used: Optional[List[str]] = None):
        self.text = text
        self.tool_calls_used = tool_calls_used or []


def _to_gemini_tools(tool_specs: List[Dict[str, Any]]):
    from google.genai import types

    decls = []
    for t in tool_specs:
        decls.append(
            types.FunctionDeclaration(
                name=t["name"],
                description=t["description"],
                parameters=t["parameters"],
            )
        )
    return [types.Tool(function_declarations=decls)]


def _to_openai_tools(tool_specs: List[Dict[str, Any]]):
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t["description"],
                "parameters": t["parameters"],
            },
        }
        for t in tool_specs
    ]


def run_tool_chat(
    provider_name: str,
    model_name: str,
    system_prompt: str,
    history: List[Dict[str, str]],
    user_message: str,
    tool_specs: List[Dict[str, Any]],
    tool_executor: Callable[[str, Dict[str, Any]], Dict[str, Any]],
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    max_rounds: int = 5,
) -> LLMResponse:
    """Execute a multi-round tool-calling chat turn with the configured LLM provider."""
    provider = (provider_name or settings.LLM_PROVIDER or "gemini").lower()
    if provider == "gemini":
        return _run_gemini(
            model_name=model_name or settings.LLM_MODEL or "gemini-2.5-flash",
            system_prompt=system_prompt,
            history=history,
            user_message=user_message,
            tool_specs=tool_specs,
            tool_executor=tool_executor,
            api_key=api_key or settings.GEMINI_API_KEY,
            max_rounds=max_rounds,
        )
    return _run_openai_compatible(
        model_name=model_name or settings.LLM_MODEL or "gpt-4o-mini",
        system_prompt=system_prompt,
        history=history,
        user_message=user_message,
        tool_specs=tool_specs,
        tool_executor=tool_executor,
        api_key=api_key or settings.LLM_API_KEY,
        base_url=base_url or settings.LLM_BASE_URL or None,
        max_rounds=max_rounds,
    )


def _run_gemini(
    model_name: str,
    system_prompt: str,
    history: List[Dict[str, str]],
    user_message: str,
    tool_specs: List[Dict[str, Any]],
    tool_executor: Callable[[str, Dict[str, Any]], Dict[str, Any]],
    api_key: str,
    max_rounds: int,
) -> LLMResponse:
    if not api_key:
        raise LLMUnavailableError("GEMINI_API_KEY is not configured.")
    try:
        from google import genai
        from google.genai import types
    except ImportError as exc:
        raise LLMUnavailableError("google-genai package is not installed.") from exc

    try:
        client = genai.Client(api_key=api_key)
        contents = []
        for msg in history[-10:]:
            role = "user" if msg["role"] == "user" else "model"
            contents.append(types.Content(role=role, parts=[types.Part.from_text(text=msg["content"])]))
        contents.append(types.Content(role="user", parts=[types.Part.from_text(text=user_message)]))

        gemini_tools = _to_gemini_tools(tool_specs) if tool_specs else None
        config = types.GenerateContentConfig(
            system_instruction=system_prompt,
            tools=gemini_tools,
            temperature=0.2,
        )

        used_tools: List[str] = []
        for _ in range(max_rounds):
            resp = client.models.generate_content(
                model=model_name,
                contents=contents,
                config=config,
            )
            fcalls = getattr(resp, "function_calls", None) or []
            if not fcalls:
                return LLMResponse(text=(resp.text or "").strip(), tool_calls_used=used_tools)

            # Append the exact model candidate content to preserve Gemini 2.5 thought_signature
            if getattr(resp, "candidates", None):
                contents.append(resp.candidates[0].content)
            else:
                model_parts = [
                    types.Part.from_function_call(name=fc.name, args=dict(fc.args or {}))
                    for fc in fcalls
                ]
                contents.append(types.Content(role="model", parts=model_parts))

            # Execute tools and append JSON-safe responses
            fn_parts = []
            for fc in fcalls:
                used_tools.append(fc.name)
                try:
                    raw_result = tool_executor(fc.name, dict(fc.args or {}))
                except Exception as tool_exc:
                    print(f"[LLMProvider] Tool '{fc.name}' error: {tool_exc}")
                    raw_result = {"error": f"Tool execution error: {tool_exc}"}
                safe_result = json.loads(json.dumps(raw_result, default=str))
                fn_parts.append(
                    types.Part.from_function_response(name=fc.name, response={"result": safe_result})
                )
            contents.append(types.Content(role="user", parts=fn_parts))

        return LLMResponse(
            text="I gathered the details, please review the summary below or ask a follow-up.",
            tool_calls_used=used_tools,
        )
    except LLMUnavailableError:
        raise
    except Exception as exc:
        print(f"[LLMProvider] Gemini error: {exc}")
        raise LLMUnavailableError(f"Gemini request failed: {exc}") from exc


def _run_openai_compatible(
    model_name: str,
    system_prompt: str,
    history: List[Dict[str, str]],
    user_message: str,
    tool_specs: List[Dict[str, Any]],
    tool_executor: Callable[[str, Dict[str, Any]], Dict[str, Any]],
    api_key: str,
    base_url: Optional[str],
    max_rounds: int,
) -> LLMResponse:
    if not api_key and not base_url:
        raise LLMUnavailableError("LLM_API_KEY or LLM_BASE_URL is not configured.")
    try:
        from openai import OpenAI
    except ImportError as exc:
        raise LLMUnavailableError("openai package is not installed.") from exc

    try:
        client = OpenAI(api_key=api_key or "ollama", base_url=base_url)
        messages: List[Dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        for msg in history[-10:]:
            messages.append({
                "role": "user" if msg["role"] == "user" else "assistant",
                "content": msg["content"],
            })
        messages.append({"role": "user", "content": user_message})

        oai_tools = _to_openai_tools(tool_specs) if tool_specs else None
        used_tools: List[str] = []

        for _ in range(max_rounds):
            kwargs: Dict[str, Any] = {"model": model_name, "messages": messages, "temperature": 0.2}
            if oai_tools:
                kwargs["tools"] = oai_tools
            resp = client.chat.completions.create(**kwargs)
            choice = resp.choices[0].message
            if not choice.tool_calls:
                return LLMResponse(text=(choice.content or "").strip(), tool_calls_used=used_tools)

            messages.append(choice.model_dump())
            for tc in choice.tool_calls:
                used_tools.append(tc.function.name)
                args = json.loads(tc.function.arguments or "{}")
                result = tool_executor(tc.function.name, args)
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": json.dumps(result, default=str),
                })

        return LLMResponse(
            text="I gathered the details, please review the summary below or ask a follow-up.",
            tool_calls_used=used_tools,
        )
    except LLMUnavailableError:
        raise
    except Exception as exc:
        raise LLMUnavailableError(f"LLM request failed: {exc}") from exc
