import sys
from .providers.tts import elevenlabs as _module
sys.modules[__name__] = _module
