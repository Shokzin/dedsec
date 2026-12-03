"""
test_regras.py — qualidade das regras do motor de analise.

Os outros testes unitarios cobrem a seguranca e a autorizacao da plataforma.
Estes cobrem o que o scanner encontra e o que ele deixa passar: cada caso
abaixo e um falso negativo, um alarme falso ou uma falha de desempenho que
ja aconteceu, para que nao volte.
"""
import time
from pathlib import Path

import pytest

from scanner.engine import pipeline as pipeline_mod
from scanner.engine.git_fetcher import GitFetcher, RepositoryRejected
from scanner.engine.local_scanner import LocalScanner
from scanner.engine.pattern_scanner import PatternScanner, SCANNABLE_EXTENSIONS, _effective_suffix


def achados(codigo: str, arquivo: str):
    return LocalScanner().scan_content(codigo, arquivo)


def cwes(codigo: str, arquivo: str) -> set:
    return {f.cwe_id for f in achados(codigo, arquivo)}


# ── 1. ReDoS na regra de SQL ────────────────────────────────────────────────

def test_sql_nao_trava_com_entrada_maliciosa():
    inicio = time.perf_counter()
    PatternScanner().scan_content('"SELECT a FROM ' * 1600, "a.js")
    assert time.perf_counter() - inicio < 1.0


def test_sql_concatenado_continua_detectado():
    assert "CWE-89" in cwes('q = "SELECT * FROM users WHERE id = " + user_id\n', "a.js")
    assert "CWE-89" in cwes('q = f"SELECT * FROM users WHERE id = {uid}"\n', "a.py")


# ── 2. Repositorio sem arquivo analisavel nao recebe nota ───────────────────

def test_coleta_ignora_linguagens_sem_regra(tmp_path):
    for nome in ("main.rs", "Program.cs", "app.cpp", "run.sh", "app.py"):
        (tmp_path / nome).write_text("x = 1\n")
    assert GitFetcher(str(tmp_path))._collect_files(str(tmp_path)) == ["app.py"]


def test_pipeline_recusa_repositorio_sem_linguagem_suportada(monkeypatch, tmp_path):
    class FetcherFalso:
        def __init__(self, *a, **k): pass
        def clone(self, url): return str(tmp_path), []

    monkeypatch.setattr(pipeline_mod, "GitFetcher", FetcherFalso)
    with pytest.raises(RepositoryRejected, match="Unsupported language"):
        pipeline_mod.ScanPipeline("id", "https://github.com/a/b").run()


# ── 3. Variantes de .env ────────────────────────────────────────────────────

@pytest.mark.parametrize("nome", [".env", ".env.local", ".env.production"])
def test_variantes_de_env_sao_analisadas(nome):
    assert _effective_suffix(Path(nome)) in SCANNABLE_EXTENSIONS
    assert "CWE-798" in cwes("DB_PASSWORD=minhasenha123\n", nome)


# ── 4. Segredos sem aspas e em formato chave: valor ─────────────────────────

@pytest.mark.parametrize("codigo, arquivo", [
    ("DB_PASSWORD=minhasenha123\n", ".env"),
    ('{"password": "minhasenha123"}\n', "config.json"),
    ('const cfg = { apiKey: "abcd1234efgh" }\n', "cfg.js"),
])
def test_segredo_detectado(codigo, arquivo):
    assert "CWE-798" in cwes(codigo, arquivo)


@pytest.mark.parametrize("codigo, arquivo", [
    ("DB_PASSWORD=your_password_here\n", ".env"),
    ('{"password": "changeme_example"}\n', "config.json"),
    ('password = "sua_senha_aqui"\n', "a.py"),
])
def test_valor_de_exemplo_nao_e_segredo(codigo, arquivo):
    assert "CWE-798" not in cwes(codigo, arquivo)


# ── 5. O relatorio nao guarda a senha inteira ───────────────────────────────

def test_trecho_de_credencial_e_mascarado():
    segredos = [f for f in achados('password = "minhasenha123"\n', "a.py") if f.cwe_id == "CWE-798"]
    assert segredos
    for f in segredos:
        assert "minhasenha123" not in f.code_snippet
        assert "********" in f.code_snippet


# ── 6, 7 e 8. Rotas do FastAPI ──────────────────────────────────────────────

ROTA_SEM_LOGIN = '''
@app.get("/users/{user_id}")
async def ler(user_id: int):
    return db.get(user_id)
'''

ROTA_COM_LOGIN = '''
@app.get("/users/{user_id}")
async def ler(user_id: int, eu=Depends(get_current_user)):
    return db.get(user_id)
'''

ROTA_SO_COM_BANCO = '''
@app.get("/users/{user_id}")
async def ler(user_id: int, db=Depends(get_db)):
    return db.get(user_id)
'''

TESTE_COM_MOCK = '''
@mock.patch("app.db")
def test_ler(user_id):
    pass
'''


def _rota_sem_auth(codigo):
    return any("Lacks Auth" in f.title for f in achados(codigo, "rotas.py"))


def test_rota_async_e_analisada():
    assert _rota_sem_auth(ROTA_SEM_LOGIN)


def test_depends_de_login_no_parametro_conta_como_autenticacao():
    assert not _rota_sem_auth(ROTA_COM_LOGIN)


def test_depends_de_banco_nao_conta_como_autenticacao():
    assert _rota_sem_auth(ROTA_SO_COM_BANCO)


def test_mock_patch_nao_e_rota():
    assert not _rota_sem_auth(TESTE_COM_MOCK)


# ── 9. os.system com concatenacao ───────────────────────────────────────────

def test_os_system_concatenado_detectado():
    assert "CWE-78" in cwes("import os\nos.system('ping ' + host)\n", "a.py")


# ── 10. YAML com SafeLoader ─────────────────────────────────────────────────

@pytest.mark.parametrize("codigo", [
    "import yaml\nyaml.load(f, Loader=yaml.SafeLoader)\n",
    "from yaml import SafeLoader\nimport yaml\nyaml.load(f, Loader=SafeLoader)\n",
])
def test_yaml_seguro_nao_e_acusado(codigo):
    assert "CWE-502" not in cwes(codigo, "a.py")


def test_yaml_inseguro_continua_detectado():
    assert "CWE-502" in cwes("import yaml\nyaml.load(f)\n", "a.py")


# ── 11 e 12. XSS e cobertura de React ───────────────────────────────────────

@pytest.mark.parametrize("codigo", [
    'el.innerHTML = ""\n',
    "el.innerHTML = ''\n",
    "el.innerHTML = DOMPurify.sanitize(html)\n",
    "if (el.innerHTML == x) {}\n",
])
def test_innerhtml_seguro_nao_e_acusado(codigo):
    assert "CWE-79" not in cwes(codigo, "a.js")


def test_innerhtml_dinamico_detectado():
    assert "CWE-79" in cwes("el.innerHTML = entrada\n", "a.js")


def test_dangerously_set_inner_html_detectado():
    assert "CWE-79" in cwes("<div dangerouslySetInnerHTML={{ __html: texto }} />\n", "a.tsx")


def test_regras_de_javascript_valem_para_tsx():
    assert "CWE-89" in cwes('const q = "SELECT * FROM t WHERE id = " + id\n', "a.tsx")


# ── 13. eval em Python: so a analise estrutural decide ──────────────────────

def test_eval_constante_nao_e_acusado():
    assert not [f for f in achados('x = eval("1 + 1")\n', "a.py") if "eval" in f.title.lower()]


def test_eval_em_comentario_nao_e_acusado():
    assert not [f for f in achados("# nunca use eval(entrada)\nx = 1\n", "a.py") if "eval" in f.title.lower()]


def test_eval_dinamico_detectado():
    assert [f for f in achados("x = eval(entrada)\n", "a.py") if "eval" in f.title.lower()]


# ── 14. IDOR ────────────────────────────────────────────────────────────────

def test_get_element_by_id_nao_e_idor():
    assert "CWE-639" not in cwes("document.getElementById(id)\n", "a.js")


def test_idor_e_so_um_palpite():
    idor = [f for f in achados("user = get_user(user_id)\n", "a.py") if f.cwe_id == "CWE-639"]
    assert idor and all(f.severity == "low" for f in idor)
