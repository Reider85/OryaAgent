"""Validity of providers.yaml (M-01)."""

import pytest

from app.core.llm.registry import ProviderSpec, load_providers


def test_providers_yaml_loads():
    providers = load_providers()
    assert len(providers) >= 20, "MVP must support 20+ providers"


def test_required_western_providers_present():
    providers = load_providers()
    for name in ("anthropic", "openai", "google", "xai"):
        assert name in providers, f"missing western provider: {name}"


def test_required_chinese_providers_present():
    providers = load_providers()
    chinese = [
        "deepseek",
        "qwen",
        "glm",
        "mimo",
        "moonshot",
        "baichuan",
        "minimax",
        "stepfun",
        "yi",
        "iflytek",
        "sensenova",
        "doubao",
        "hunyuan",
        "ernie",
    ]
    for name in chinese:
        assert name in providers, f"missing chinese provider: {name}"


def test_aggregator_and_local_providers_present():
    providers = load_providers()
    for name in (
        "openrouter",
        "together",
        "groq",
        "fireworks",
        "siliconflow",
        "nvidia",
        "cerebras",
        "sambanova",
        "ollama",
        "lmstudio",
        "vllm",
        "sglang",
        "llamacpp",
        "tgi",
        "localai",
        "jan",
        "gpt4all",
    ):
        assert name in providers, f"missing provider: {name}"


def test_every_provider_has_required_fields():
    for name, spec in load_providers().items():
        assert spec.default_model, f"{name}: default_model missing"
        assert spec.adapter in (
            "anthropic",
            "openai",
            "google_genai",
            "openai_compat",
        ), f"{name}: bad adapter {spec.adapter}"
        if spec.adapter == "openai_compat" or spec.tier != "western":
            assert spec.base_url, f"{name}: base_url required for openai_compat"


def test_cloud_providers_have_env_var():
    for name, spec in load_providers().items():
        if spec.tier == "local":
            assert spec.api_key_placeholder, (
                f"{name}: local provider needs placeholder key"
            )
        else:
            assert spec.env_var, f"{name}: cloud provider needs env_var"


def test_openrouter_has_attribution_headers():
    spec = load_providers()["openrouter"]
    assert "HTTP-Referer" in spec.extra_headers
    assert "X-Title" in spec.extra_headers


def test_gateway_and_zai_providers_present():
    providers = load_providers()
    zen = providers["opencode-zen"]
    assert zen.adapter == "openai_compat"
    assert zen.base_url == "https://opencode.ai/inference/v1"
    assert zen.env_var == "OPENCODE_ZEN_API_KEY"

    go = providers["opencode-go"]
    assert go.adapter == "openai_compat"
    assert go.base_url == "https://opencode.ai/inference/go/v1"
    assert go.env_var == "OPENCODE_GO_API_KEY"

    zai = providers["zai"]
    assert zai.adapter == "openai_compat"
    assert zai.base_url == "https://api.z.ai/api/paas/v4"
    assert zai.env_var == "ZAI_API_KEY"
    assert zai.default_model == "glm-4.5-flash"


def test_health_path_field_for_local_servers():
    """MVP-POLISH-5: health-path dispatch is declarative, not name-based."""
    providers = load_providers()
    assert providers["ollama"].health_path == "/api/tags"
    assert providers["lmstudio"].health_path == "/v1/models"
    for name, spec in providers.items():
        if spec.health_path is not None:
            assert spec.health_path.startswith("/"), (
                f"{name}: health_path must start with /"
            )


def test_provider_spec_validates_adapter_pattern():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        ProviderSpec(name="bad", adapter="bogus", default_model="x", env_var="X")


def test_provider_spec_rejects_health_path_without_slash():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        ProviderSpec(
            name="bad",
            adapter="openai_compat",
            default_model="x",
            base_url="http://localhost:1/v1",
            health_path="api/tags",
        )


def test_sglang_provider_spec_and_mocked_endpoints():
    import httpx

    providers = load_providers()
    spec = providers["sglang"]
    assert spec.adapter == "openai_compat"
    assert spec.base_url == "http://localhost:30000/v1"
    assert spec.env_var is None
    assert spec.api_key_placeholder == "EMPTY"
    assert spec.health_path == "/v1/models"
    assert spec.default_model == "local-model"
    assert spec.tier == "local"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models" and request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "local-model"}]})
        if request.url.path == "/v1/chat/completions" and request.method == "POST":
            return httpx.Response(
                200,
                json={
                    "id": "chatcmpl-1",
                    "choices": [{"message": {"role": "assistant", "content": "ok"}}],
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    with httpx.Client(base_url=spec.base_url, transport=transport) as client:
        models_resp = client.get("/models")
        assert models_resp.status_code == 200
        assert models_resp.json()["data"][0]["id"] == spec.default_model

        chat_resp = client.post(
            "/chat/completions",
            json={
                "model": spec.default_model,
                "messages": [{"role": "user", "content": "ping"}],
            },
        )
        assert chat_resp.status_code == 200
        assert chat_resp.json()["choices"][0]["message"]["content"] == "ok"
