import json
import typing as t
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Config:
    game_path: Path
    cache_path: Path
    assetbrowser_dir: Path
    models_dir: Path | None = None
    tools_dir: Path | None = None
    rdm4_path: Path | None = None
    texconv_path: Path | None = None
    filedb_reader_path: Path | None = None

    @classmethod
    def from_json(cls, path: Path | str) -> t.Self:
        if isinstance(path, str):
            path = Path(path)
        config_folder = path.resolve().parent

        with path.open("r") as f:
            data = json.load(f)

        def resolve_path(value: str | Path) -> Path:
            p = Path(value)
            if not p.is_absolute():
                p = config_folder / p
            return p

        optional_keys = ["models_dir", "tools_dir", "rdm4_path", "texconv_path", "filedb_reader_path"]
        optional_kwargs: dict[str, Path | None] = {}
        for key in optional_keys:
            raw = data.get(key)
            optional_kwargs[key] = resolve_path(raw) if raw is not None else None

        return cls(
            game_path=resolve_path(data["game_path"]),
            cache_path=resolve_path(data["cache_path"]),
            assetbrowser_dir=resolve_path(data["assetbrowser_dir"]),
            **optional_kwargs,
        )
