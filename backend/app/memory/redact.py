"""Remove secrets from text before it is stored as memory."""

import re

MASK = "[REDACTED]"

_PATTERNS = [
    # PEM private key blocks
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    # Authorization: Bearer <token>
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"),
    # AIVORA tokens
    re.compile(r"\b(?:agt|own)_[A-Za-z0-9_-]{16,}"),
    # OpenAI / Anthropic style keys
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    # GitHub tokens
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    # AWS access key ids
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    # Slack tokens
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
]

# key=value / key: value / "key": "value" where the key names a secret
_KV = re.compile(
    r"""(?ix)
    (["']?[\w.-]*(?:password|passwd|pwd|secret|token|api[_-]?key|apikey|access[_-]?key|private[_-]?key|client[_-]?secret)[\w.-]*["']?
     \s*[:=]\s*)
    (["']?)([^\s"',;]{3,})(\2)
    """
)


def redact(text: str) -> str:
    if not text:
        return text
    out = text
    for p in _PATTERNS:
        if p.groups:
            out = p.sub(lambda m: m.group(1) + MASK, out)
        else:
            out = p.sub(MASK, out)
    out = _KV.sub(lambda m: f"{m.group(1)}{m.group(2)}{MASK}{m.group(4)}", out)
    return out
