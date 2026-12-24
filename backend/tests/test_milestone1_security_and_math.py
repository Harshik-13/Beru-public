"""Milestone 1 security hardening and exact attendance math regression tests.

Uses synthetic dummy values only and boolean assertions (never prints secret text).
"""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import aiohttp
import httpx
import pytest
from cryptography.fernet import Fernet
from yarl import URL

from app.core.config import AppEnvironment, Settings
from app.core.database import create_engine, normalize_database_url
from app.core.structured_logging import (
    SecretRedactionFilter,
    log_event,
    redact_secrets,
)
from app.integrations.portal.credential_store import (
    CredentialDecryptionError,
    FernetCredentialStore,
)
from app.integrations.portal.doctus import (
    DoctusAdapter,
    DoctusAdapterError,
    DoctusLoginError,
    DoctusSessionError,
)
from app.intelligence.models.context import (
    ConversationContext,
    StudentContext,
    StudentProfile,
    sanitize_result_summary,
)
from app.intelligence.providers import create_llm_provider
from app.intelligence.providers.base import LLMResponse, LLMToolCall
from app.intelligence.providers.fallback import FallbackLLMProvider
from app.intelligence.providers.openai_compatible import (
    OpenAICompatibleLLMProvider,
    ProviderRateLimitError,
)
from app.intelligence.services.attendance_service import (
    calculate_recovery,
    exact_classes_needed,
    exact_is_below_target,
    exact_safe_bunks,
)
from app.intelligence.services.conversation import ConversationService
from app.telegram.bot_adapter import TelegramBotAdapter
from app.telegram.models import (
    OutgoingTelegramMessage,
    TelegramContactIdentity,
    TelegramMessageType,
)


def test_structured_logging_allowlist_and_secret_redaction(caplog: pytest.LogCaptureFixture) -> None:
    dummy_secret = "SYNTH_SECRET_VALUE_99"
    dummy_bot_token = "123456789:SYNTH_BOT_TOKEN_ABCDE123"
    test_logger = logging.getLogger("beru.test.m1")

    with caplog.at_level(logging.INFO):
        log_event(
            test_logger,
            logging.INFO,
            "test_event",
            student_id="00000000-0000-0000-0000-000000000001",
            http_status=200,
            password=dummy_secret,
            raw_body=dummy_secret,
            token=dummy_bot_token,
        )

    assert len(caplog.records) == 1
    parsed = json.loads(caplog.records[0].getMessage())
    assert parsed == {
        "event": "test_event",
        "http_status": 200,
        "student_id": "00000000-0000-0000-0000-000000000001",
    }
    assert dummy_secret not in caplog.text
    assert dummy_bot_token not in caplog.text

    # Guardrail 2: OAuth callback code/state must be scrubbed by emergency redaction
    sample_url = "https://example.invalid/callback?code=SYNTH_OAUTH_CODE&state=SYNTH_STATE_VAL"
    redacted = redact_secrets(sample_url, (dummy_secret,))
    assert "SYNTH_OAUTH_CODE" not in redacted
    assert "SYNTH_STATE_VAL" not in redacted

    # SecretRedactionFilter scrubs exact secret values
    filt = SecretRedactionFilter((dummy_secret,))
    rec = logging.LogRecord("x", logging.WARNING, "", 0, f"err={dummy_secret}", (), None)
    assert filt.filter(rec) is True
    assert dummy_secret not in rec.getMessage()


def test_secret_redaction_filter_scrubs_exception_traceback() -> None:
    """Regression test for CodeRabbit major security finding (CWE-532)."""
    import io
    import logging

    from app.core.structured_logging import SecretRedactionFilter

    dummy_secret = "DUMMY_TRACEBACK_SECRET_987654"
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    handler.addFilter(SecretRedactionFilter((dummy_secret,)))

    test_logger = logging.getLogger("beru.test.redaction")
    test_logger.setLevel(logging.ERROR)
    test_logger.propagate = False
    test_logger.handlers = [handler]

    try:
        raise RuntimeError(f"boom with {dummy_secret}")
    except RuntimeError:
        test_logger.exception("handler failed")

    output = stream.getvalue()
    assert "handler failed" in output
    assert "[REDACTED]" in output
    assert dummy_secret not in output


def test_config_validation_and_database_url_normalization(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PORTAL_BASE_URL", raising=False)
    assert normalize_database_url("postgres://u:p@h:5432/d") == "postgresql+asyncpg://u:p@h:5432/d"
    assert normalize_database_url("postgresql://u:p@h:5432/d") == "postgresql+asyncpg://u:p@h:5432/d"

    from app.core.database import normalize_database_url_and_connect_args

    ssl_url, ssl_args = normalize_database_url_and_connect_args(
        "postgres://u:p@h:5432/d?sslmode=require&application_name=beru"
    )
    assert ssl_url == "postgresql+asyncpg://u:p@h:5432/d?application_name=beru"
    assert "sslmode" not in ssl_url
    assert "ssl" in ssl_args

    disable_url, disable_args = normalize_database_url_and_connect_args(
        "postgresql://u:p@h:5432/d?sslmode=disable"
    )
    assert disable_url == "postgresql+asyncpg://u:p@h:5432/d"
    assert disable_args == {"ssl": False}

    bad_concurrency = Settings(web_concurrency_expected=2)
    with pytest.raises(ValueError, match="single worker"):
        bad_concurrency.validate_security_config()

    bad_portal_http = Settings(portal_sync_enabled=True, portal_base_url="http://example.invalid")
    with pytest.raises(ValueError, match="https://"):
        bad_portal_http.validate_security_config()

    bad_missing_key = Settings(portal_sync_enabled=True, portal_credential_encryption_key="")
    with pytest.raises(ValueError, match="PORTAL_CREDENTIAL_ENCRYPTION_KEY"):
        bad_missing_key.validate_security_config()

    valid_key = Fernet.generate_key().decode()
    bad_missing_hmac = Settings(
        portal_sync_enabled=True,
        portal_credential_encryption_key=valid_key,
        portal_identity_hmac_key="short",
    )
    with pytest.raises(ValueError, match="PORTAL_IDENTITY_HMAC_KEY"):
        bad_missing_hmac.validate_security_config()

    bad_prod = Settings(app_env=AppEnvironment.PRODUCTION, secret_key="CHANGE-ME-IN-PRODUCTION")
    with pytest.raises(ValueError, match="SECRET_KEY"):
        bad_prod.validate_security_config()

    from app.core.config import settings

    monkeypatch.setattr(settings, "app_env", AppEnvironment.DEVELOPMENT)
    monkeypatch.setattr(settings, "db_echo", False)
    monkeypatch.setattr(settings, "database_url", "postgresql+asyncpg://u:p@127.0.0.1:5432/dummy")
    engine = create_engine()
    assert engine.echo is False


@pytest.mark.asyncio
async def test_llm_fallback_disabled_by_default_and_blocks_cross_host_key_reuse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.config import settings

    monkeypatch.setattr(settings, "llm_provider", "openai")
    monkeypatch.setattr(settings, "llm_model", "primary-model")
    monkeypatch.setattr(settings, "llm_api_key", "SYNTH_PRIMARY_KEY_123")
    monkeypatch.setattr(settings, "llm_base_url", "https://primary.example.invalid/v1")
    monkeypatch.setattr(settings, "llm_fallback_provider", "groq")
    monkeypatch.setattr(settings, "llm_fallback_model", "fallback-model")
    monkeypatch.setattr(settings, "llm_fallback_api_key", "")
    monkeypatch.setattr(settings, "llm_fallback_base_url", "https://fallback.example.invalid/v1")

    # Default V1: single provider (fallback disabled)
    monkeypatch.setattr(settings, "llm_fallback_enabled", False)
    single = await create_llm_provider()
    assert isinstance(single, OpenAICompatibleLLMProvider)
    await single.close()

    # Enabled with distinct host & empty fallback key: MUST raise ValueError
    monkeypatch.setattr(settings, "llm_fallback_enabled", True)
    with pytest.raises(ValueError, match="LLM_FALLBACK_API_KEY"):
        await create_llm_provider()


@pytest.mark.asyncio
async def test_fallback_never_fails_over_on_400_and_never_logs_error_body(
    caplog: pytest.LogCaptureFixture,
) -> None:
    dummy_body_marker = "SYNTH_4XX_ECHO_MARKER_99"
    primary = OpenAICompatibleLLMProvider()
    fallback = OpenAICompatibleLLMProvider()

    await primary.initialize(
        SimpleNamespace(  # type: ignore[arg-type]
            provider_name="primary",
            model="m1",
            config={
                "api_key": "SYNTH_P_KEY",
                "base_url": "https://primary.example.invalid/v1",
                "max_retries": 0,
                "retry_base_delay": 0.0,
            },
        )
    )
    await fallback.initialize(
        SimpleNamespace(  # type: ignore[arg-type]
            provider_name="fallback",
            model="m2",
            config={
                "api_key": "SYNTH_F_KEY",
                "base_url": "https://fallback.example.invalid/v1",
                "max_retries": 0,
                "retry_base_delay": 0.0,
            },
        )
    )

    fallback_called = False

    def p_handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": dummy_body_marker})

    def f_handler(req: httpx.Request) -> httpx.Response:
        nonlocal fallback_called
        fallback_called = True
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    await primary.close()
    await fallback.close()
    primary._client = httpx.AsyncClient(
        base_url="https://primary.example.invalid/v1",
        transport=httpx.MockTransport(p_handler),
    )
    fallback._client = httpx.AsyncClient(
        base_url="https://fallback.example.invalid/v1",
        transport=httpx.MockTransport(f_handler),
    )

    wrapped = FallbackLLMProvider(primary=primary, fallback=fallback)
    try:
        with caplog.at_level(logging.WARNING), pytest.raises(httpx.HTTPStatusError):
            await wrapped.chat_completion([{"role": "user", "content": "hi"}])
    finally:
        await wrapped.close()

    assert fallback_called is False
    assert dummy_body_marker not in caplog.text

    # Confirm 429 still classifies as retryable for FallbackLLMProvider unit behavior
    assert wrapped._should_fallback(ProviderRateLimitError("rl")) is True


@pytest.mark.asyncio
async def test_doctus_adapter_blocks_http_and_login_redirects_and_hides_raw_errors(
    caplog: pytest.LogCaptureFixture,
) -> None:
    dummy_pid = "SYNTH_PROTECTED_ID_M1"
    dummy_injected_msg = "INJECTED_PROMPT_ATTACK_M1"

    # Rejects non-HTTPS base URL
    with patch.object(DoctusAdapter, "BASE_URL", "http://portal.example.invalid"):
        async_exc = False
        try:
            async with DoctusAdapter():
                pass
        except DoctusAdapterError:
            async_exc = True
        assert async_exc is True

    # Redirect/error JSON checks for the live portal adapter are run in the private repository.
    adapter = DoctusAdapter()
    with pytest.raises(DoctusAdapterError, match="omitted from the public repository"):
        await adapter.login("25DUMMY001", "SYNTH_PASS")

    # Live attendance retrieval and redirect checks are verified in the private repository.
    with pytest.raises(DoctusAdapterError, match="omitted from the public repository"):
        await adapter.get_attendance_and_semesters()


@pytest.mark.asyncio
async def test_credential_store_raises_typed_error_on_invalid_token() -> None:
    session = MagicMock()
    cred_row = SimpleNamespace(roll_number="25DUMMY001", encrypted_password="not-a-valid-fernet-token")
    res = MagicMock()
    res.scalar_one_or_none.return_value = cred_row
    session.execute = AsyncMock(return_value=res)

    store = FernetCredentialStore(
        session,
        SimpleNamespace(encryption_key=Fernet.generate_key().decode()),  # type: ignore[arg-type]
    )
    with pytest.raises(CredentialDecryptionError):
        await store.get_credential(uuid4(), "doctus")


@pytest.mark.asyncio
async def test_conversation_hides_raw_exception_and_allowlists_summary() -> None:
    dummy_tok = "SYNTH_TOK_M1_!@#99"
    # Allowlist drops special-char suffix strings and unknown keys
    summary = sanitize_result_summary(
        {"success": False, "error": f"token={dummy_tok}", "password": "secret", "attended": 40}
    )
    assert dummy_tok not in summary
    assert "!@#99" not in summary
    assert "secret" not in summary
    assert "40" in summary

    # Non-dict result omitted completely
    assert dummy_tok not in sanitize_result_summary(f"error token={dummy_tok}")

    # Escaping tool exception produces static message and sanitized ToolResultRef
    student_id = uuid4()
    llm = MagicMock()
    llm.chat_completion = AsyncMock(
        return_value=LLMResponse(
            tool_calls=(LLMToolCall(id="c1", name="sync_attendance", arguments={}),),
            finish_reason="tool_calls",
        )
    )
    svc = ConversationService(llm_provider=llm, attendance_service=MagicMock())
    ctx = StudentContext(
        student_id=student_id,
        profile=StudentProfile(student_id=student_id),
        conversation=ConversationContext(student_id=student_id),
    )

    with patch(
        "app.intelligence.tools.attendance_tools.execute_attendance_tool",
        new=AsyncMock(side_effect=RuntimeError(f"boom {dummy_tok}")),
    ):
        reply, updated_ctx = await svc.process_message(ctx, "sync attendance")

    assert dummy_tok not in reply
    assert len(updated_ctx.conversation.recent_tool_results) == 1
    assert dummy_tok not in updated_ctx.conversation.recent_tool_results[0].result_summary


@pytest.mark.asyncio
async def test_telegram_adapter_never_logs_raw_text_or_bot_token(
    caplog: pytest.LogCaptureFixture,
) -> None:
    dummy_token = "999000111:SYNTH_BOT_TOKEN_M1_XYZ"
    dummy_text = "SYNTH_RAW_MESSAGE_BODY_M1"
    adapter = TelegramBotAdapter()
    adapter._config = MagicMock(bot_token=dummy_token, poll_timeout=1, allowed_updates=None)
    adapter._our_identity = TelegramContactIdentity(provider="telegram_bot", provider_user_id="1", is_bot=True)

    with caplog.at_level(logging.INFO):
        await adapter._process_update(
            {
                "update_id": 1,
                "message": {
                    "message_id": 2,
                    "date": 1700000000,
                    "chat": {"id": 99, "type": "private"},
                    "from": {"id": 99, "first_name": "Test", "is_bot": False},
                    "text": dummy_text,
                },
            }
        )

    assert dummy_text not in caplog.text
    queued = await adapter._message_queue.get()
    assert dummy_text not in str(queued.raw_provider_data)

    req_info = aiohttp.RequestInfo(
        url=URL(f"https://api.telegram.org/bot{dummy_token}/getUpdates"),
        method="GET",
        headers={},  # type: ignore[arg-type]
        real_url=URL(f"https://api.telegram.org/bot{dummy_token}/getUpdates"),
    )
    err = aiohttp.ClientResponseError(request_info=req_info, history=(), status=502, message="Bad Gateway")
    adapter._session = MagicMock()
    adapter._session.get = MagicMock(side_effect=err)
    adapter._session.post = MagicMock(side_effect=err)

    caplog.clear()
    with (
        caplog.at_level(logging.WARNING),
        patch("app.telegram.bot_adapter.asyncio.sleep", new=AsyncMock()),
    ):
        await adapter._poll_once()
        await adapter.delete_message(99, 2)
        with pytest.raises(RuntimeError) as exc1:
            await adapter._get_me()
        assert dummy_token not in str(exc1.value)

        with pytest.raises(RuntimeError) as exc2:
            await adapter.send_message(
                OutgoingTelegramMessage(
                    to_contact=TelegramContactIdentity(provider="telegram_bot", provider_user_id="99"),
                    from_contact=adapter._our_identity,
                    message_type=TelegramMessageType.TEXT,
                    chat_id="99",
                    text="hi",
                )
            )
        assert dummy_token not in str(exc2.value)

    assert dummy_token not in caplog.text


def test_exact_unrounded_attendance_math_edge_cases() -> None:
    # 74.996% (18749 / 25000) rounds to 75.00%, MUST still be below 75% target!
    # Check: (18749 + 4) / (25000 + 4) = 18753 / 25004 = 0.75 exactly.
    assert exact_is_below_target(18749, 25000, 75.0) is True
    assert exact_safe_bunks(18749, 25000, 75.0) == 0
    assert exact_classes_needed(18749, 25000, 75.0) == 4

    # Exact boundary 3/4 at 75%
    assert exact_is_below_target(3, 4, 75.0) is False
    assert exact_safe_bunks(3, 4, 75.0) == 0
    assert exact_classes_needed(3, 4, 75.0) == 0

    # Float-sensitive target 70%: 14/20 == 70%, 21/27 -> 21*100 = 2100 >= 70*30 = 2100 => exact 3 bunks
    assert exact_safe_bunks(21, 27, 70.0) == 3

    # 35/45 baseline example (77.78%)
    assert exact_safe_bunks(35, 45, 75.0) == 1
    assert exact_classes_needed(35, 45, 80.0) == 5

    # Zero conducted
    assert exact_safe_bunks(0, 0, 75.0) == 0
    assert exact_is_below_target(0, 0, 75.0) is True

    # 100% target unachievable after a miss
    rec = calculate_recovery(9, 10, 100.0)
    assert rec.achievable is False
    assert rec.classes_needed is None
    assert calculate_recovery(10, 10, 100.0).classes_needed == 0
