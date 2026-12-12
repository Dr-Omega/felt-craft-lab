import os
from pathlib import Path
from typing import Annotated

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

ModelId = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")]
REVISION = "512459554fec9f66efc3cad148b54cdebd530e98"


def local_weight(root: Path, name: str) -> Path:
    path = (root / name).resolve()
    if (":" in name or Path(name).is_absolute() or ".." in Path(name).parts
            or not path.is_relative_to(root.resolve()) or path.suffix != ".safetensors"):
        raise ValueError("Expected a local safetensors file under its configured root")
    return path


class Registry(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    toolkit: Path
    hf_home: Path
    model_root: Path
    dit: str
    text_encoder: str
    video_vae: str
    lora_root: Path
    loras: dict[ModelId, str]
    max_waiting: int = Field(default=2, ge=0, le=16, strict=True)
    wait_seconds: float = Field(default=120, gt=0, le=1800, strict=True)

    @property
    def models(self):
        return {"base": None, **{key: local_weight(self.lora_root, name)
                                 for key, name in self.loras.items()}}

    @property
    def components(self):
        return {key + "_path": str(local_weight(self.model_root, getattr(self, key)))
                for key in ("dit", "text_encoder", "video_vae")}

    @model_validator(mode="after")
    def validate_weights(self):
        if "base" in self.loras or len(set(self.models.values())) != len(self.loras) + 1:
            raise ValueError("Reserved ID or repeated LoRA file")
        if len(set(self.components.values())) != 3:
            raise ValueError("Expected three distinct components")
        return self

    def check_files(self):
        for path in [*self.components.values(), *self.models.values()]:
            if path and not Path(path).is_file():
                raise FileNotFoundError(path)


def read_config():
    default = Path(__file__).with_name("config.example.yaml")
    return Registry.model_validate(yaml.safe_load(
        Path(os.getenv("FELT_CONFIG", default)).read_text(encoding="utf8")))
