"""Where requests go. A model is named by a reference:

    anthropic/claude-opus-5.5               an OpenRouter model (pay per use, OPENROUTER_API_KEY)
    openrouter:anthropic/claude-opus-5.5    the same, spelled out
    chatgpt:gpt-6.2-astra                   a model on your ChatGPT plan (Sign in with ChatGPT)

Each backend turns the agent's conversation into one request and the reply into a Reply.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import chatgpt
from . import transcript as tx
from .auth import ChatGPTAuth
from .openrouter import APIError, Client, Reply, find_model
from .session import write_json

if TYPE_CHECKING:
    from .agent import Agent

PROVIDERS = ("openrouter", "chatgpt")


class BackendError(Exception):
    pass


def parse_ref(ref: str) -> tuple[str, str]:
    provider, sep, model = ref.partition(":")
    if sep and provider in PROVIDERS and model:
        return provider, model
    return "openrouter", ref


def canonical(ref: str) -> str:
    provider, model = parse_ref(ref)
    return model if provider == "openrouter" else f"{provider}:{model}"


def image_input(info: dict[str, Any] | None) -> bool | None:
    """None: not advertised. An explicitly attached image can then be tried, with API-rejection recovery."""
    modes = ((info or {}).get("architecture") or {}).get("input_modalities")
    return "image" in modes if isinstance(modes, list) else None


class Backend:
    provider = ""
    billing = "usd"                       # usd: cost per call; plan: covered by a subscription

    def __init__(self, cfg: dict[str, Any], model: str, info: dict[str, Any] | None, client: Client) -> None:
        self.cfg, self.model, self.info, self.client = cfg, model, info, client
        self.ref = canonical(f"{self.provider}:{model}")
        self.effort_warned = False

    def request(self, agent: Agent) -> Reply:
        raise NotImplementedError

    def explain(self, exc: APIError) -> str | None:
        return None

    def auth_hint(self) -> str:
        return ""

    def efforts(self) -> list[str] | None:
        return ((self.info or {}).get("reasoning") or {}).get("supported_efforts")

    def effort(self, agent: Agent) -> str | None:
        """The configured effort if this model takes it; else None (the model's default), with one warning."""
        effort = self.cfg.get("reasoning_effort")
        params = (self.info or {}).get("supported_parameters")
        if not effort or (params is not None and "reasoning" not in params):
            return None
        supported = self.efforts()
        if supported and effort not in supported:
            if not self.effort_warned:
                self.effort_warned = True
                agent.ui("warning", text=f"{self.ref} does not take reasoning effort {effort!r} "
                                         f"(it takes {', '.join(supported)}); using the model's default")
            return None
        return effort


class OpenRouterBackend(Backend):
    provider = "openrouter"

    def body(self, agent: Agent) -> dict[str, Any]:
        cfg, info = self.cfg, self.info or {}
        msgs = tx.outgoing(agent.items, bool(cfg["keep_reasoning"]), self.ref, send_images=agent.supports_images())
        messages = [{"role": "system", "content": agent.prompt}] + tx.chat_messages(msgs)
        cache = cfg["cache_control"]
        if cache is True or (cache == "auto" and self.model.startswith("anthropic/")):
            messages = tx.mark_cache(messages)
        body: dict[str, Any] = {"model": self.model, "messages": messages, "tools": agent.tools, "stream": True,
                                "usage": {"include": True}}
        if cfg["web_search"]:
            body["tools"].append({"type": "openrouter:web_search"})
            body["max_tool_calls"] = 3  # bound hosted tool steps per request (not local calls)
        effort = self.effort(agent)
        if effort:
            body["reasoning"] = {"effort": effort}
        limit = cfg.get("max_output_tokens") or (info.get("top_provider") or {}).get("max_completion_tokens")
        window = info.get("context_length")
        if limit and window:
            limit = max(1024, min(int(limit), int(window) - agent.prompt_estimate() - 1024))
        if limit and agent.output_cap:
            limit = min(int(limit), agent.output_cap)
        if limit:
            body["max_tokens"] = int(limit)
        if cfg.get("provider"):
            body["provider"] = cfg["provider"]
        body.update(cfg.get("request_extra") or {})
        return body

    def request(self, agent: Agent) -> Reply:
        return self.client.chat(self.body(agent), agent.meta["turn"], agent.ui)

    def auth_hint(self) -> str:
        return f" Check {self.cfg['api_key_env']}."


class ChatGPTBackend(Backend):
    provider = "chatgpt"
    billing = "plan"

    def body(self, agent: Agent) -> dict[str, Any]:
        msgs = tx.outgoing(agent.items, bool(self.cfg["keep_reasoning"]), self.ref, send_images=agent.supports_images())
        body: dict[str, Any] = {"model": self.model, "instructions": agent.prompt,
                                "input": chatgpt.to_input(msgs, self.ref), "tools": chatgpt.tools(agent.tools),
                                "tool_choice": "auto", "parallel_tool_calls": True, "stream": True, "store": False,
                                "include": ["reasoning.encrypted_content"],
                                "prompt_cache_key": agent.meta.get("uuid")}
        if self.cfg["web_search"]:
            body["tools"].append({"type": "web_search"})  # hosted, not a local function
        effort = self.effort(agent)
        body["reasoning"] = {"summary": "auto", **({"effort": effort} if effort else {})}
        return body

    def request(self, agent: Agent) -> Reply:
        return self.client.stream("/responses", self.body(agent), agent.meta["turn"], agent.ui,
                                  chatgpt.ResponsesAssembler)

    def explain(self, exc: APIError) -> str | None:
        return chatgpt.explain(exc)

    def auth_hint(self) -> str:
        return " Run /login (or `freeloop login`) to sign in to ChatGPT again."


def openrouter_catalog(cfg: dict[str, Any], root: Path, refresh: bool = False) -> list[dict[str, Any]] | None:
    return Client(cfg["api_base"], None).models(root / "models.json", refresh=refresh)


def chatgpt_models(auth: ChatGPTAuth, root: Path, api_base: str = chatgpt.API_BASE,
                   refresh: bool = False) -> list[dict[str, Any]]:
    """The account's models, cached for an hour per account (the list is per account, not global)."""
    import json
    cache = root / "chatgpt-models.json"
    acct = (auth.account() or {}).get("email")
    try:
        cached = json.loads(cache.read_text(encoding="utf-8"))
        if not refresh and cached.get("account") == acct and time.time() - cached.get("fetched_at", 0) < 3600:
            return cached["models"]
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    models = chatgpt.list_models(api_base, auth.token())
    try:
        write_json(cache, {"account": acct, "fetched_at": time.time(), "models": models}, indent=None)
    except OSError:
        pass  # The cache is optional; the fetched list is still usable.
    return models


def make(cfg: dict[str, Any], root: Path, ref: str, catalog: list[dict[str, Any]] | None, session_uuid: str,
         auth: ChatGPTAuth | None = None, chatgpt_base: str = chatgpt.API_BASE, env: dict[str, str] | None = None,
         check_model: bool = True) -> Backend:
    """A backend for *ref*, checked: the model exists for its provider and the credentials are there."""
    import os
    env = os.environ if env is None else env
    provider, model = parse_ref(ref)
    common = dict(idle_timeout_s=cfg["stream_idle_timeout_s"], max_retries=cfg["request_max_retries"],
                  retry_budget_s=cfg["retry_budget_s"], retry_base_s=cfg["retry_base_s"], session_id=session_uuid)
    if provider == "openrouter":
        key = env.get(cfg["api_key_env"])
        if not key:
            raise BackendError(f"set {cfg['api_key_env']} to an OpenRouter API key (https://openrouter.ai/keys) to "
                               f"use {model}, or pick a ChatGPT plan model after /login")
        info = find_model(catalog, model)
        if check_model and catalog is not None and info is None:
            raise BackendError(f"OpenRouter has no model {model!r}; see `freeloop models`")
        if info and "tools" not in (info.get("supported_parameters") or ["tools"]):
            raise BackendError(f"{model} does not support tool calling, which this agent needs")
        return OpenRouterBackend(cfg, model, info, Client(cfg["api_base"], key, **common))
    auth = auth or ChatGPTAuth(root)
    if not auth.account():
        raise BackendError("not signed in to ChatGPT: run /login (or `freeloop login`)")
    plan_models: list[dict] = []
    if check_model:
        try:
            plan_models = chatgpt_models(auth, root, chatgpt_base)
            slugs = [m["slug"] for m in plan_models]
        except Exception:  # noqa: BLE001 -- the list is a check, not a requirement: let the request decide
            slugs = []
        if slugs and model not in slugs:
            raise BackendError(f"your ChatGPT plan has no model {model!r}; it has {', '.join(slugs)}")
    # context window and efforts come from the OpenRouter listing of the same OpenAI model, when it has one
    info = find_model(catalog, f"openai/{model}")
    # Prefer the subscription's own advertised input modalities over the analogous API model's.
    plan = next((m for m in plan_models if m["slug"] == model), {})
    if "input_modalities" in plan:
        info = {**(info or {}), "architecture": {"input_modalities": plan["input_modalities"]}}
    client = Client(chatgpt_base, auth.token, classify=chatgpt.classify, **common)
    client.session_id = None                       # x-session-id is an OpenRouter header
    return ChatGPTBackend(cfg, model, info, client)
