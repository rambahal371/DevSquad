"""
These tests need no external dependencies beyond pytest — `ast` is stdlib.
Verified to pass by direct script execution during generation; run with
`pytest tests/test_chunker.py -v` once pytest is installed.
"""
from devsquad.libs.rag.chunker import chunk_python_file


def test_splits_class_and_function():
    source = """
class Foo:
    def bar(self):
        return 1

def standalone():
    return 2
"""
    chunks = chunk_python_file("sample.py", source)
    assert len(chunks) == 3
    types = {c.symbol_name: c.chunk_type for c in chunks}
    assert types["Foo"] == "class"
    assert types["bar"] == "function"
    assert types["standalone"] == "function"


def test_falls_back_to_module_on_syntax_error():
    chunks = chunk_python_file("broken.py", "def bad(:\n  pass")
    assert len(chunks) == 1
    assert chunks[0].chunk_type == "module"


def test_module_level_only_code():
    chunks = chunk_python_file("script.py", "x = 1\nprint(x)\n")
    assert len(chunks) == 1
    assert chunks[0].chunk_type == "module"
