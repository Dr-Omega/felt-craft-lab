import re

from pydantic import BaseModel, ConfigDict, Field

from .model_registry import ModelId

TRIGGER = re.compile(r"(?<![a-z0-9_])feltcraft_style(?![a-z0-9_])", re.I | re.ASCII)


class Generate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True,
                              allow_inf_nan=False)
    prompt: str = Field(min_length=1, max_length=2048)
    model_id: ModelId
    width: int = Field(default=1024, ge=1024, le=2048, multiple_of=1024)
    height: int = Field(default=1024, ge=1024, le=2048, multiple_of=1024)
    seed: int = Field(default=42, ge=0, le=2**32 - 1)
    steps: int = Field(default=6, ge=1, le=6)
    guidance_scale: float = Field(default=1, ge=1, le=1)
    lora_scale: float = Field(default=1, ge=0, le=2)

    def text(self):
        if self.model_id == "base" or self.lora_scale == 0:
            return self.prompt
        clean = TRIGGER.sub(" ", self.prompt).strip(" ,，\t\n")
        return ("feltcraft_style " + clean).rstrip()
