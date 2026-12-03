"""Test double for OpenCode: behaves like a stand-in agent following the brief.

It reads the attached brief, appends a line to app.js (in scope), and if the brief mentions MISBEHAVE it also
edits README.md (out of scope) so the ledger's scope check can be tested. A model named broken* fails
immediately, like a model that hit its usage limit."""

import os
import sys
from pathlib import Path

prompt, brief_path = sys.argv[1], sys.argv[2]
model = sys.argv[3] if len(sys.argv) > 3 else ""
assert "attached hand-off brief" in prompt
assert not Path("AIVORA_BRIEF.md").exists(), "the brief must not be written into the repo"
brief = Path(brief_path).read_text(encoding="utf-8")
assert "Hand-off from" in brief and "AIVORA_REPORT.md" in brief
assert os.environ.get("OPENCODE_CONFIG"), "runner must pass the locked-down config"
assert os.environ.get("PWD") == os.getcwd(), "PWD must be pinned to the worktree"
if model.startswith("broken"):
    print('{"type":"error","error":{"message":"model not supported"}}')
    sys.exit(1)
if model.startswith("partial"):  # does some work, then hits a usage limit mid-run
    Path("public/partial.js").write_text("// started by first model\n", encoding="utf-8")
    print('{"type":"tool_use","part":{"tool":"write"}}')
    print('{"type":"error","error":{"type":"provider.free-limit","message":"Free usage limit reached"}}')
    sys.exit(1)

Path("last_brief.txt").write_text(brief, encoding="utf-8") if "KEEP_BRIEF" in brief else None
src = Path("public/app.js")
src.write_text(src.read_text() + "// stand-in: added retry\n")
Path("public/new_helper.js").write_text("export const retry = 3;\n")
if "MISBEHAVE" in brief:
    Path("README.md").write_text("changed by stand-in\n")
Path("AIVORA_REPORT.md").write_text("## Steps\n- 1: done: added retry\n## Files changed\n- public/app.js: retry\n## Open questions\n- none\n")
print('{"type":"text","part":{"type":"text","text":"done"}}')
