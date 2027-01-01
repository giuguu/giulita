"""Un mismo edificio escrito de dos formas sale una sola vez en Departamentos."""

import ast
import unicodedata
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAMES = {"_slug_archivo", "group_departments_by_condo"}


def load_functions():
    tree = ast.parse((ROOT / "app.py").read_text(encoding="utf-8"))
    body = [n for n in tree.body if getattr(n, "name", None) in NAMES]
    ns = {"unicodedata": unicodedata}
    exec(compile(ast.Module(body, []), "app.py", "exec"), ns)
    return ns


class CondoGroupTests(unittest.TestCase):
    def test_spellings_share_one_group(self):
        ns = load_functions()
        rows = [{"id": i, "condo": c} for i, c in enumerate(
            ("Serena Pacifico", "Serena Pacífico", "Oceanic", "serena pacífico ", "Serena Pacífico"))]
        groups = ns["group_departments_by_condo"](rows)
        self.assertEqual(set(groups), {"Serena Pacífico", "Oceanic"})
        self.assertEqual([d["id"] for d in groups["Serena Pacífico"]], [0, 1, 3, 4])
        slugs = [ns["_slug_archivo"](name) for name in groups]
        self.assertEqual(len(slugs), len(set(slugs)))  # claves de Streamlit únicas


if __name__ == "__main__":
    unittest.main()
