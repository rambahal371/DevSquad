"""
AST-based code chunking.

Naive fixed-size text chunking is a well-known weak point for code RAG —
it splits functions/classes mid-body. This chunks at function and class
boundaries instead, using Python's built-in `ast` module (no dependency).
"""
import ast
from dataclasses import dataclass


@dataclass
class CodeChunk:
    file_path: str
    symbol_name: str | None
    chunk_type: str  # "function" | "class" | "module"
    content: str


def chunk_python_file(file_path: str, source: str) -> list[CodeChunk]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        # if it doesn't parse, fall back to treating the whole file as one module chunk
        return [CodeChunk(file_path=file_path, symbol_name=None, chunk_type="module", content=source)]

    lines = source.splitlines()
    chunks: list[CodeChunk] = []
    covered_line_ranges: list[tuple[int, int]] = []

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            start = node.lineno - 1
            end = getattr(node, "end_lineno", node.lineno)
            content = "\n".join(lines[start:end])
            chunk_type = "class" if isinstance(node, ast.ClassDef) else "function"
            chunks.append(CodeChunk(
                file_path=file_path, symbol_name=node.name, chunk_type=chunk_type, content=content,
            ))
            covered_line_ranges.append((start, end))

    if not chunks:
        # no functions/classes found (e.g. a script with top-level code only)
        chunks.append(CodeChunk(file_path=file_path, symbol_name=None, chunk_type="module", content=source))

    return chunks


def chunk_repo(repo_path: str, extensions: tuple[str, ...] = (".py",)) -> list[CodeChunk]:
    import os
    all_chunks: list[CodeChunk] = []
    for root, _dirs, files in os.walk(repo_path):
        if any(skip in root for skip in (".git", "node_modules", "__pycache__", ".venv", "venv")):
            continue
        for fname in files:
            if fname.endswith(extensions):
                fpath = os.path.join(root, fname)
                try:
                    with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                        source = f.read()
                except OSError:
                    continue
                all_chunks.extend(chunk_python_file(fpath, source))
    return all_chunks
