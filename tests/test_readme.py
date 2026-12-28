"""The README's examples: each one is Python, and each call in it is one the client takes. It reads the README beside
these tests, so the public package checks its own page."""

import ast
import inspect
import re
from pathlib import Path

import pytest
from flowpydisk import Data, FlowpyDisk

README = (Path(__file__).resolve().parents[1] / "README.md").read_text()
BLOCKS = re.findall(r"^```python\n(.*?)^```", README, re.M | re.S)
DATA = Data(api_key="fdd_test")
#: The names the examples give a client.
CLIENTS = {"client": FlowpyDisk(api_key="fd_test"), "data": DATA, "mine": DATA.as_reader(all=True)}


def problems(code: str) -> list[str]:
    """Each call on a client that the client would refuse, and each use of one its `with` block closed."""
    found, closed = [], set()
    for statement in ast.parse(code).body:
        for node in ast.walk(statement):
            if isinstance(node, ast.Name) and node.id in closed and isinstance(node.ctx, ast.Load):
                found.append(f"{node.id} is used after its `with` block closed it")
            if isinstance(node, ast.Call) and (text := ast.unparse(node.func)).split(".")[0] in CLIENTS:
                root, *names = text.split(".")
                target = CLIENTS[root]
                for name in names:
                    target = getattr(target, name, None)
                try:
                    inspect.signature(target).bind(*node.args, **{k.arg: k for k in node.keywords if k.arg})
                except TypeError as e:
                    found.append(f"{text}: {e}")
        if isinstance(statement, ast.With):
            closed |= {i.optional_vars.id for i in statement.items if isinstance(i.optional_vars, ast.Name)}
    return found


@pytest.mark.parametrize("block", BLOCKS, ids=[b.splitlines()[0][:40] for b in BLOCKS])
def test_an_example_is_calls_the_client_takes(block):
    assert problems(block) == []


def test_the_examples_were_read_and_no_client_is_used_closed():
    assert len(BLOCKS) >= 5
    assert problems("\n".join(BLOCKS)) == []


def test_the_page_names_where_a_key_is_made():
    assert "Settings > Developer" not in README and "API keys & webhooks" in README


def test_the_reader_refuses_what_it_is_for():
    assert problems("client.storage.nowhere()") and problems("data.files.get('w')") and problems("data.me(1)")
    assert problems("with FlowpyDisk() as client:\n    client.me\nclient.storage.list_files()")
    assert problems("client.storage.list_files(scope='all')\ndata.me()") == []
