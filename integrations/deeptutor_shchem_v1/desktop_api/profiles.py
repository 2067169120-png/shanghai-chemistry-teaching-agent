"""Model profiles, connectivity checks and the local usage ledger."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ..desktop_provider_probe import (
    ProviderConnectionResult,
    connection_result_from_state,
    run_connection_test,
)
from ..model_provider_settings import (
    ModelProviderSettingsError,
    validate_model_token_limit,
)
from .contracts import (
    DesktopFacadeError,
    ProviderProfileInput,
    ProviderProfileSummary,
)


class ProfileOperations:
    """Model profiles, connectivity checks and the local usage ledger."""

    @staticmethod
    def _effective_profile_capabilities(value: Mapping[str, Any]) -> tuple[str, ...]:
        capabilities = (
            value["effective_capabilities"]
            if "effective_capabilities" in value
            else value.get("capabilities", ())
        )
        if not isinstance(capabilities, (list, tuple)) or not all(
            isinstance(item, str) for item in capabilities
        ):
            return ()
        return tuple(capabilities)

    @staticmethod
    def _profile_token_limit(value: Any, *, field: str) -> int | None:
        try:
            return validate_model_token_limit(value, field=field)
        except ModelProviderSettingsError as exc:
            label = "输入" if field == "max_input_tokens" else "输出"
            raise DesktopFacadeError(
                exc.code, f"模型{label}上限须留空，或填写 1 至 1000000 的整数。"
            ) from None

    @staticmethod
    def _profile_summary(value: Mapping[str, Any]) -> ProviderProfileSummary:
        capabilities = ProfileOperations._effective_profile_capabilities(value)
        last_probe = value.get("last_probe")
        last_test = (
            connection_result_from_state(last_probe)
            if isinstance(last_probe, Mapping)
            and last_probe.get("status")
            in {"succeeded", "failed", "cancelled", "stale"}
            else None
        )
        return ProviderProfileSummary(
            profile_id=str(value.get("profile_id") or ""),
            provider_name=str(value.get("display_name") or "未命名模型服务"),
            base_url=str(value.get("base_url") or ""),
            model_id=str(value.get("model_id") or ""),
            api_style=str(value.get("api_style") or "responses"),
            capabilities=capabilities,
            key_saved=value.get("credential_state") == "configured",
            revision=str(value.get("revision") or ""),
            last_connection_test=last_test,
            max_input_tokens=ProfileOperations._profile_token_limit(
                value.get("max_input_tokens"), field="max_input_tokens"
            ),
            max_output_tokens=ProfileOperations._profile_token_limit(
                value.get("max_output_tokens"), field="max_output_tokens"
            ),
        )

    def list_provider_profiles(self) -> tuple[ProviderProfileSummary, ...]:
        return tuple(
            self._profile_summary(value) for value in self._providers.list_metadata()
        )

    def save_provider_profile(
        self, request: ProviderProfileInput
    ) -> ProviderProfileSummary:
        # Validate before any metadata or credential mutation (including rotation).
        max_input_tokens = self._profile_token_limit(
            request.max_input_tokens, field="max_input_tokens"
        )
        max_output_tokens = self._profile_token_limit(
            request.max_output_tokens, field="max_output_tokens"
        )
        existing = {
            str(value.get("profile_id")): value
            for value in self._providers.list_metadata()
        }.get(request.profile_id)
        capabilities = ["text"]
        data_classes = ["synthetic_only", "question_text_redacted"]
        image_egress = "deny"
        if request.vision_enabled:
            capabilities.extend(("vision", "structured_output"))
            data_classes.extend(("source_page_image", "student_answer_image"))
            image_egress = "teacher_confirmed_visual_pages"
        payload = {
            "profile_id": request.profile_id,
            "provider_kind": "openai_compatible",
            "provider_id": "openai_compatible",
            "display_name": request.provider_name,
            "model_id": request.model_id,
            "base_url": request.base_url,
            "api_style": request.api_style,
            "local_endpoint_policy": "deny",
            "capabilities": capabilities,
            "allowed_data_classes": data_classes,
            "image_egress": image_egress,
            "max_input_tokens": max_input_tokens,
            "max_output_tokens": max_output_tokens,
        }
        expected_revision = str(existing.get("revision")) if existing else None
        if existing and existing.get("credential_state") == "configured":
            endpoint_changed = any(
                existing.get(key) != payload.get(key)
                for key in ("base_url", "api_style", "provider_kind", "provider_id")
            )
            if endpoint_changed:
                if not request.key_value:
                    raise DesktopFacadeError(
                        "key_rotation_required",
                        "更改模型服务地址时，请同时输入新的 Key。",
                    )
                removed = self._providers.delete_credential(
                    request.profile_id,
                    expected_revision=str(expected_revision),
                )
                expected_revision = str(removed.get("revision"))
        saved = self._providers.upsert_metadata(
            payload,
            expected_revision=expected_revision,
        )
        if request.key_value:
            saved = self._providers.put_credential(
                request.profile_id,
                request.key_value,
                expected_revision=str(saved.get("revision")),
            )
        return self._profile_summary(saved)

    def has_visual_profile(self) -> bool:
        return any(
            profile.key_saved
            and {"vision", "structured_output"}.issubset(profile.capabilities)
            for profile in self.list_provider_profiles()
        )

    def _model_usage_store(self):
        from ..desktop_model_usage import ModelUsageStore
        return ModelUsageStore(self.paths.state_root / "model-usage-v1")

    def model_usage_summary(self) -> dict[str, Any]:
        return self._model_usage_store().summary()

    def model_usage_calls(self, limit: int = 500) -> list[dict[str, Any]]:
        return self._model_usage_store().list_calls(limit=limit)

    def model_usage_prices(self) -> list[dict[str, Any]]:
        return self._model_usage_store().prices()

    def _model_usage_profile(self, profile_id: str) -> Mapping[str, Any]:
        profile = next((value for value in self._providers.list_metadata()
                        if value.get("profile_id") == profile_id), None)
        if profile is None:
            raise DesktopFacadeError("model_not_configured", "请选择已保存的模型配置。")
        return profile

    def save_model_usage_price(self, profile_id: str, *, currency: str,
                              input_price_per_million: str, output_price_per_million: str,
                              cached_input_price_per_million: str | None = None) -> dict[str, Any]:
        profile = self._model_usage_profile(profile_id)
        return self._model_usage_store().set_price(
            profile_id, str(profile["provider_id"]), str(profile["model_id"]), currency=currency,
            input_price_per_million=input_price_per_million, output_price_per_million=output_price_per_million,
            cached_input_price_per_million=cached_input_price_per_million,
        )

    def remove_model_usage_price(self, profile_id: str) -> None:
        profile = self._model_usage_profile(profile_id)
        self._model_usage_store().remove_price(profile_id, str(profile["provider_id"]), str(profile["model_id"]))

    def export_model_usage(self, destination: str | Path) -> Path:
        return self._model_usage_store().export(destination)

    def test_provider_connection(
        self,
        profile_id: str,
        *,
        expected_revision: str,
        confirmed: bool,
        is_cancelled: Callable[[], bool] = lambda: False,
    ) -> tuple[ProviderConnectionResult, ProviderProfileSummary | None]:
        if not self._connection_test_lock.acquire(blocking=False):
            raise DesktopFacadeError(
                "probe_in_progress", "连接测试正在进行，请等待结束。"
            )
        try:
            result = run_connection_test(
                self._providers,
                profile_id,
                expected_revision=expected_revision,
                confirmed=confirmed,
                is_cancelled=is_cancelled,
                transport=self._connection_test_transport,
            )
            # A persisted receipt changes the revision, even when the test fails.
            refreshed = next(
                (
                    item
                    for item in self.list_provider_profiles()
                    if item.profile_id == profile_id
                ),
                None,
            )
            return result, refreshed
        finally:
            self._connection_test_lock.release()

    def has_text_profile(self) -> bool:
        return any(
            profile.key_saved and "text" in profile.capabilities
            for profile in self.list_provider_profiles()
        )
