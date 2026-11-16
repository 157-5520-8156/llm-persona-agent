from copy import deepcopy
from functools import lru_cache
import yaml
_SAFE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
@lru_cache(maxsize=8)
def _parse(text: str) -> object:
    return yaml.load(text, Loader=_SAFE_LOADER)
def load_yaml_text(text: str) -> object:
    return deepcopy(_parse(text))
