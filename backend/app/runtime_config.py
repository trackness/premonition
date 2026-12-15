import json
from typing import Annotated

from fastapi import APIRouter, Depends, Response
from opentelemetry.sdk.resources import Resource
from pydantic import AnyHttpUrl, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

router = APIRouter()


class FrontendTelemetrySettings(BaseSettings):
    # A rejected value may carry a credential.
    model_config = SettingsConfigDict(env_ignore_empty=True, hide_input_in_errors=True)

    logs_endpoint: AnyHttpUrl | None = Field(
        None, validation_alias="FRONTEND_OTEL_LOGS_ENDPOINT"
    )
    traces_endpoint: AnyHttpUrl | None = Field(
        None, validation_alias="FRONTEND_OTEL_TRACES_ENDPOINT"
    )

    @field_validator("logs_endpoint", "traces_endpoint")
    @classmethod
    def without_credentials(cls, value: AnyHttpUrl | None) -> AnyHttpUrl | None:
        if value is not None and (value.username or value.password):
            raise ValueError("must not carry credentials")
        return value


def get_frontend_telemetry_settings() -> FrontendTelemetrySettings:
    return FrontendTelemetrySettings()


@router.get("/runtime-config.js", include_in_schema=False)
def runtime_config(
    settings: Annotated[
        FrontendTelemetrySettings,
        Depends(get_frontend_telemetry_settings, scope="lifespan"),
    ],
) -> Response:
    endpoints = settings.model_dump(mode="json")
    config = {
        "telemetry": {
            "logsEndpoint": endpoints["logs_endpoint"],
            "tracesEndpoint": endpoints["traces_endpoint"],
            "serviceName": f"{Resource.create().attributes['service.name']}-web",
        }
    }
    return Response(
        f"window.__RUNTIME_CONFIG__ = {json.dumps(config)};\n",
        media_type="text/javascript",
        headers={"Cache-Control": "no-cache"},
    )
