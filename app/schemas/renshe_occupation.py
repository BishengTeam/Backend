"""Admin payloads for the configurable occupation/trade catalog."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class RensheOccupationMaterial(BaseModel):
    model_config = ConfigDict(extra="ignore")
    kind: str = Field(..., max_length=64)
    name: str = Field("", max_length=128)
    required: bool = True
    extensions: list[str] = Field(default_factory=list, max_length=5)
    max_bytes: int | None = Field(None, ge=1)
    max_count: int = Field(1, ge=1, le=1)


class RensheOccupationCheck(BaseModel):
    model_config = ConfigDict(extra="ignore")
    key: str = Field(..., min_length=1, max_length=64)
    label: str = Field(..., min_length=1, max_length=128)
    description: str = Field(..., min_length=1, max_length=1000)


class RensheOccupationPathWrite(BaseModel):
    model_config = ConfigDict(extra="ignore")
    grade: int = Field(..., ge=1, le=5)
    application_type: str = Field(..., max_length=16)
    path_key: str = Field(..., max_length=32)
    condition_text: str = Field("", max_length=2000)
    export_condition_text: str | None = Field(None, max_length=2000)
    materials: list[RensheOccupationMaterial] = Field(default_factory=list, max_length=20)
    review_checks: list[RensheOccupationCheck] = Field(default_factory=list, max_length=40)
    enabled: bool = True


class RensheOccupationWrite(BaseModel):
    model_config = ConfigDict(extra="ignore")
    occupation_title: str = Field(..., min_length=1, max_length=128)
    occupation_name: str = Field(..., min_length=1, max_length=128)
    official_code: str = Field(..., min_length=1, max_length=64)
    related_majors: str = Field("", max_length=8000)
    related_occupations: str = Field("", max_length=8000)
    institution_types: list[str] = Field(default_factory=list, max_length=3)
    status: Literal["draft", "available", "disabled"] = "draft"
    paths: list[RensheOccupationPathWrite] | None = Field(None, max_length=20)
