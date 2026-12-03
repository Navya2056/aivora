import os
import sys
import tempfile
from pathlib import Path

# Isolated data dir + database + fake stand-in, set before app modules import settings.
_TMP = Path(tempfile.mkdtemp(prefix="AIVORA_test_"))
os.environ["AIVORA_DATA_DIR"] = str(_TMP / "data")
os.environ["DATABASE_URL"] = "sqlite:///" + (_TMP / "test.db").as_posix()
os.environ["AIVORA_OWNER_TOKEN"] = "own_test_owner_token"
os.environ["EMBEDDING_PROVIDER"] = "hash"
os.environ["AGENT_FLOOR_URL"] = ""  # tests never post to a live Agent Floor
os.environ["OPENCODE_BIN"] = str(Path(__file__).parent / "fake_standin.py")
os.environ["AIVORA_PROTECTED_DIRS"] = str(_TMP)  # the test root plays the role of "Desktop"
for _n in ("plain-proj", "init-me", "too-many", "plain-app", "other"):  # test projects live under Temp (AppData)
    os.environ["AIVORA_ALLOW_DIRS"] = os.pathsep.join(filter(None, [os.environ.get("AIVORA_ALLOW_DIRS"), str(_TMP / _n)]))

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "scripts"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

OWNER = {"Authorization": "Bearer own_test_owner_token"}


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="session")
def tmp_root():
    return _TMP


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}
