from pathlib import Path

from .security import make_templates

templates = make_templates(str(Path(__file__).resolve().parent / "templates"))
