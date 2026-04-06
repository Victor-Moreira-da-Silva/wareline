from flask import Flask, render_template, request
import psycopg2
from psycopg2 import extras
import re
from striprtf.striprtf import rtf_to_text

app = Flask(__name__)

# ============================================================
# CONEXÃO
# ============================================================
def conectar():
    try:
        conn = psycopg2.connect(
            dbname="db1",
            user="admin_victor",
            password="senha_segura",
            host="10.0.0.44",
            port="5438"
        )
        return conn
    except psycopg2.OperationalError as e:
        print(f"ERRO DE CONEXÃO: {e}")
        return None
    except Exception as e:
        print(f"ERRO INESPERADO NA CONEXÃO: {e}")
        return None


# ============================================================
# BUSCAR PACIENTES POR NOME/CPF
# ============================================================
def buscar_pacientes(nome, cpf):
    conn = conectar()
    if conn is None:
        return [], {}

    def normalizar_nome(valor):
        return " ".join((valor or "").strip().lower().split())

    def tokens_nome_relevantes(valor):
        tokens = re.findall(r"[a-zA-ZÀ-ÿ0-9]+", (valor or "").lower())
        stopwords = {"da", "de", "do", "das", "dos", "e"}
        relevantes = [t for t in tokens if t not in stopwords]
        return relevantes if relevantes else tokens

    resultados = []
    atendimentos_por_codpac = {}
    cur = None
    try:
        cur = conn.cursor(cursor_factory=extras.DictCursor)

        query = """
            SELECT codpac, nomepac, datanasc, sexo, cpfpac, cartaosus, situacao, inativo
            FROM "PACIENTE"."cadpac"
            WHERE 1=1
        """
        params = []

        if nome:
            tokens_nome = tokens_nome_relevantes(nome)
            for token in tokens_nome:
                query += " AND nomepac ILIKE %s"
                params.append(f"%{token}%")

        if cpf:
            query += " AND REPLACE(REPLACE(REPLACE(cpfpac, '.', ''), '-', ''), '/', '') = %s"
            params.append(cpf)

        query += " ORDER BY nomepac LIMIT 200"
        cur.execute(query, params)
        resultados = [dict(r) for r in cur.fetchall()]

          # Se o nome exato não for encontrado, tenta uma busca por nomes similares.
        if nome and not cpf:
            nome_normalizado = normalizar_nome(nome)
            encontrou_exato = any(
                normalizar_nome(r.get("nomepac")) == nome_normalizado
                for r in resultados
            )

            if not encontrou_exato:
                tokens_nome = tokens_nome_relevantes(nome)
                min_tokens_match = 2 if len(tokens_nome) >= 2 else 1
                tokens_match_expr = " + ".join(
                    ["CASE WHEN nomepac ILIKE %s THEN 1 ELSE 0 END" for _ in tokens_nome]
                ) or "0"

                query_similar = f"""
                    WITH candidatos AS (
                        SELECT
                            codpac,
                            nomepac,
                            datanasc,
                            sexo,
                            cpfpac,
                            cartaosus,
                            situacao,
                            inativo,
                            ({tokens_match_expr}) AS tokens_match,
                            CASE WHEN nomepac ILIKE %s THEN 1 ELSE 0 END AS nome_completo_match
                        FROM "PACIENTE"."cadpac"
                    )
                    SELECT codpac, nomepac, datanasc, sexo, cpfpac, cartaosus, situacao, inativo
                    FROM candidatos
                    WHERE nome_completo_match = 1 OR tokens_match >= %s
                    ORDER BY
                        nome_completo_match DESC,
                        tokens_match DESC,
                        ABS(CHAR_LENGTH(nomepac) - %s),
                        nomepac
                    LIMIT 200
                """
                params_similar = [f"%{token}%" for token in tokens_nome]
                params_similar.extend([f"%{nome}%", min_tokens_match, len(nome)])
                cur.execute(query_similar, params_similar)
                resultados = [dict(r) for r in cur.fetchall()]

          # Query complementar de atendimentos recentes para os codpacs retornados.
        lista_codpacs = [r["codpac"] for r in resultados if r.get("codpac") is not None]
        if lista_codpacs:
            query_atendimentos = """
                SELECT a.numatend,
                       p.nomepac,
                       a.tipoatend,
                       a.datatend::date AS data,
                       a.datatend::time AS hora,
                       a.situacao,
                       a.codserv,
                       a.codpac
                FROM "PACIENTE"."arqatend" a
                JOIN "PACIENTE"."cadpac" p
                     ON p.codpac = a.codpac
                WHERE a.codpac = ANY(%s)
                   OR a.codpacres = ANY(%s)
                ORDER BY a.datatend DESC
                LIMIT 300
            """
            cur.execute(query_atendimentos, (lista_codpacs, lista_codpacs))
            atendimentos_raw = [dict(r) for r in cur.fetchall()]

            for atendimento in atendimentos_raw:
                codpac_atendimento = atendimento.get("codpac")
                if codpac_atendimento is None:
                    continue
                atendimentos_por_codpac.setdefault(codpac_atendimento, []).append(atendimento)

    except psycopg2.Error as e:
        print(f"Erro SQL ao buscar pacientes: {e}")

    finally:
        if cur is not None:
            cur.close()
        conn.close()

    return resultados, atendimentos_por_codpac


# ============================================================
# BUSCAR TODOS OS CODPACS PARA UM CPF
# ============================================================
def buscar_todos_codpacs_por_cpf(cpf):
    conn = conectar()
    if conn is None:
        return []

    resultados = []
    try:
        cur = conn.cursor()

        cur.execute("""
            SELECT codpac
            FROM "PACIENTE"."cadpac"
            WHERE REPLACE(REPLACE(REPLACE(cpfpac, '.', ''), '-', ''), '/', '') = %s
        """, (cpf,))

        resultados = [r[0] for r in cur.fetchall()]

    except Exception as e:
        print(f"Erro SQL ao buscar codpacs: {e}")

    finally:
        cur.close()
        conn.close()

    return resultados


# ============================================================
# PRONTUÁRIO FINANCEIRO
# ============================================================
def buscar_prontuario_financeiro_por_lista_codpacs(lista_codpacs):
    if not lista_codpacs:
        return []

    conn = conectar()
    if conn is None:
        return []

    registros = []
    try:
        cur = conn.cursor(cursor_factory=extras.DictCursor)

        query = """
WITH Master_Atendimentos AS (
    SELECT numatend, datatend AS databert_mestre, codpac 
    FROM "PACIENTE"."arqatend" 
    WHERE codpac = ANY(%s)
    
    UNION ALL 
    
    SELECT numatend, datatend AS databert_mestre, codpac 
    FROM "PACIENTE"."bi_reinternacao" 
    WHERE codpac = ANY(%s)
    
    UNION ALL
    
    SELECT numatend, datatri AS databert_mestre, codpac 
    FROM "PACIENTE"."triagem"
    WHERE codpac = ANY(%s)
)

SELECT DISTINCT
    MA.numatend,
    MA.databert_mestre,
    a.situacao AS situacao,
    a.codserv AS servico,
    a.codesp AS especialidade,
    a.codcc AS setor,
    a.matriatend AS matricula,
    a.guiasolic AS guia,
    a.codpriori AS classificacao,
    a.tipoatend AS tipoatend_mestre,
    c.numconta,
    c.databert,
    c.datafech,
    c.dataint,
    c.datasai,
    c.cidprin,
    c.dsprocprin,
    c.procprin,
    a.codprest,
    p.nomeprest AS medico,
    cp.nomepac,
    cp.planopac,
    cp.cartaosus,
    CASE
        WHEN a.tipoatend = 'I' THEN TRUE
        WHEN EXISTS (
            SELECT 1 FROM "PACIENTE"."bi_reinternacao" r WHERE r.numatend = MA.numatend
        ) THEN TRUE
        ELSE FALSE
    END AS internacao
FROM Master_Atendimentos MA
LEFT JOIN "PACIENTE"."arqatend" a ON MA.numatend = a.numatend
LEFT JOIN "PACIENTE"."cadprest" p ON a.codprest = p.codprest
LEFT JOIN "PACIENTE"."contas" c ON MA.numatend = c.numatend
LEFT JOIN "PACIENTE"."cadpac" cp ON MA.codpac = cp.codpac
WHERE MA.codpac = ANY(%s)
ORDER BY internacao DESC, MA.databert_mestre DESC
"""

        cur.execute(query, (lista_codpacs, lista_codpacs, lista_codpacs, lista_codpacs))
        registros = [dict(r) for r in cur.fetchall()]

        if len(registros) > 0:
            print("\n\n=== COLUNAS RETORNADAS PELO POSTGRES ===")
            print(list(registros[0].keys()))
            print("=========================================\n\n")

    except Exception as e:
        print(f"Erro SQL no prontuário financeiro: {e}")

    finally:
        cur.close()
        conn.close()

    return registros


# ============================================================
# PRONTUÁRIO COMPLETO
# ============================================================
def montar_prontuario_completo(cpf):
    lista_codpacs = buscar_todos_codpacs_por_cpf(cpf)
    if not lista_codpacs:
        return None, None, None, None

    codpac = lista_codpacs[0]

    conn = conectar()
    if conn is None:
        return None, None, None, None

    paciente = None
    triagens_raw = []
    evolucoes_raw = []
    internacoes_raw = []

    try:
        cur = conn.cursor(cursor_factory=extras.DictCursor)

        # Paciente
        cur.execute("""
            SELECT nomepac, datanasc, nomemae, nomepai, cpfpac, rgpac, cartaosus, planopac
            FROM "PACIENTE"."cadpac"
            WHERE codpac = %s
        """, (codpac,))
        paciente = cur.fetchone()

        # Triagens
        cur.execute("""
            SELECT numatend, queixa, alergias, usamedic, pas, datatri
            FROM "PACIENTE"."triagem"
            WHERE codpac = ANY(%s)
            ORDER BY datatri DESC
        """, (lista_codpacs,))
        triagens_raw = cur.fetchall()

        triagens_por_atendimento = {
            t["numatend"]: {
                "queixa": t["queixa"],
                "alergias": t["alergias"],
                "usamedic": t["usamedic"],
                "pas": t["pas"],
                "datatri": t["datatri"]
            }
            for t in triagens_raw
        }

        # Buscar todos os numatend do paciente
        cur.execute("""
            SELECT numatend
            FROM "PACIENTE"."arqatend"
            WHERE codpac = ANY(%s)
            UNION
            SELECT numatend
            FROM "PACIENTE"."bi_reinternacao"
            WHERE codpac = ANY(%s)
            UNION
            SELECT numatend
            FROM "PACIENTE"."triagem"
            WHERE codpac = ANY(%s)
        """, (lista_codpacs, lista_codpacs, lista_codpacs))
        lista_numatends = [r[0] for r in cur.fetchall()]

        # Evoluções (usando numatend)
        cur.execute("""
            SELECT numatend, numseq, datagrav, codprest, corpotexto
            FROM "PACIENTE"."evomed"
            WHERE numatend = ANY(%s)
            ORDER BY datagrav DESC
        """, (lista_numatends,))
        evolucoes_raw = cur.fetchall()

        # Internações
        cur.execute("""
            SELECT numatend, datatend, datasai, cidprin, categoria, codcc, coduni
            FROM "PACIENTE"."bi_reinternacao"
            WHERE codpac = ANY(%s)
            ORDER BY datatend DESC
        """, (lista_codpacs,))
        internacoes_raw = cur.fetchall()

    except Exception as e:
        print(f"Erro SQL ao montar prontuário: {e}")

    finally:
        cur.close()
        conn.close()

    if not paciente:
        return None, None, None, None

    atendimentos = {}

    for e in evolucoes_raw:
        texto_rtf = str(e["corpotexto"]) if e["corpotexto"] else ""
        try:
            texto = rtf_to_text(texto_rtf)
        except:
            texto = texto_rtf

        blocos = re.split(r"\n\s*At:\s*", texto)
        evolucoes = ["At: " + bloco.strip() for bloco in blocos if bloco.strip()]

        atend = atendimentos.setdefault(e["numatend"], {
            "numseq": e["numseq"],
            "datagrav": e["datagrav"],
            "codprest": e["codprest"],
            "evolucoes": [],
            "triagem": triagens_por_atendimento.get(e["numatend"])
        })

        atend["evolucoes"].extend(evolucoes)

    return dict(paciente), codpac, atendimentos, [dict(i) for i in internacoes_raw]

# ============================================================
# PRESCRIÇÃO
# ============================================================

import psycopg2
from psycopg2 import extras

# Assumindo que sua função conectar() já está definida em outro lugar
# from seu_modulo_conexao import conectar 

def buscar_prescricoes_por_cpf(cpf, termo_busca=None):
    """
    Busca prescrições por CPF.
    :param cpf: CPF do paciente (com ou sem formatação).
    :param termo_busca: (Opcional) Nome do medicamento para filtrar (ex: 'DIPIRONA').
    """
    conn = conectar()
    if conn is None:
        return []

    resultados = []
    try:
        cur = conn.cursor(cursor_factory=extras.DictCursor)

        # QUERY ajustada para incluir o JOIN com tabprod
        base_query = """
            SELECT c.numprescr,
                   c.datasol,
                   p.nomepac,
                   p.cpfpac,
                   -- Nome consolidado: se houver codprod, pega da tabprod; senão usa a descrição da prescrição
                   COALESCE(tp.descricao, i.descritem, i.descricao) AS medicamento_nome,
                   -- Colunas detalhadas
                   i.codprod,
                   i.descritem,
                   i.descricao AS instrucoes,
                   i.qtdtotal,
                   i.periodo,
                   i.via,
                   i.dataini,
                   i.datafim
            FROM "PACIENTE"."cabpresc" c
            JOIN "PACIENTE"."itmpresc" i 
                 ON c.numprescr = i.numprescr
            JOIN "PACIENTE"."arqatend" a 
                 ON c.numatend = a.numatend
            JOIN "PACIENTE"."cadpac" p 
                 ON a.codpac = p.codpac
            LEFT JOIN "PACIENTE"."tabprod" tp
                 ON i.codprod = tp.codprod
            WHERE REPLACE(REPLACE(REPLACE(p.cpfpac, '.', ''), '-', ''), '/', '') = %s
        """

        params = [cpf]

        # Se foi passado um termo de busca (ex: 'DIPIRONA'), adiciona o filtro
        if termo_busca:
            base_query += """ 
                AND (
                    tp.descricao ILIKE %s
                    OR i.descritem ILIKE %s
                    OR i.descricao ILIKE %s
                ) 
            """
            termo_like = f"%{termo_busca}%"
            params.extend([termo_like, termo_like, termo_like])

        # Ordenação e Limite para evitar travar o banco
        base_query += " ORDER BY c.datasol DESC LIMIT 100;"

        cur.execute(base_query, tuple(params))
        
        # Converte para dicionário para facilitar o uso no front-end
        resultados = [dict(r) for r in cur.fetchall()]

    except Exception as e:
        print(f"Erro SQL ao buscar prescrições: {e}")

    finally:
        if 'cur' in locals():
            cur.close()
        if 'conn' in locals():
            conn.close()

    return resultados


# ============================================================
# FILTRO PARA FORMATAR DATAS
# ============================================================

from datetime import datetime

@app.template_filter('datetimeformat')
def datetimeformat(value, fmt="%d/%m/%Y %H:%M"):

    # 1️⃣ Se já é datetime do PostgreSQL → só formatar
    if isinstance(value, datetime):
        return value.strftime(fmt)

    if not value:
        return ""

    value_str = str(value).split('-')[0].strip()

    # 2️⃣ Tenta vários formatos possíveis
    formatos = [
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%dT%H:%M:%S",       # ISO
        "%Y-%m-%d",                # Só data
    ]

    for f in formatos:
        try:
            dt = datetime.strptime(value_str, f)
            return dt.strftime(fmt)
        except:
            pass

    # 3️⃣ Se nada funcionar → retorna como veio
    return value_str

# ============================================================
# ROTAS
# ============================================================
@app.route("/")
def index():
    return render_template("index.html")


@app.route("/buscar", methods=["POST"])
def buscar():
    nome = (request.form.get("nome") or "").strip()
    cpf_input = request.form.get("cpf")
    cpf_limpo = ''.join(filter(str.isdigit, cpf_input)) if cpf_input else ''

    # Evita pesquisa vazia que pode causar varredura completa desnecessária.
    if not nome and not cpf_limpo:
        return render_template(
            "erro.html",
            mensagem="Informe ao menos o nome ou CPF para realizar a pesquisa."
        ), 400

    pacientes, atendimentos_por_codpac = buscar_pacientes(nome, cpf_limpo)
    return render_template(
        "resultados.html",
        pacientes=pacientes,
        atendimentos_por_codpac=atendimentos_por_codpac
    )


@app.route("/prescricoes", methods=["GET"])
def prescricoes():
    cpf = request.args.get("cpf")
    if not cpf:
        return "Informe um CPF na URL, ex: /prescricoes?cpf=30763867861"

    prescricoes = buscar_prescricoes_por_cpf(cpf)
    if not prescricoes:
        return render_template("erro.html",
                               mensagem=f"Nenhuma prescrição encontrada para CPF {cpf}."
                               ), 404

    return render_template("prescricao.html", prescricoes=prescricoes, cpf=cpf)


@app.route("/prontuario_financeiro/<cpf_original>")
def prontuario_financeiro(cpf_original):
    cpf_limpo = ''.join(filter(str.isdigit, cpf_original))

    lista_codpacs = buscar_todos_codpacs_por_cpf(cpf_limpo)

    if not lista_codpacs:
        return render_template("erro.html",
                               mensagem=f"Nenhum paciente encontrado com CPF {cpf_original} para dados financeiros."
                               ), 404

    registros = buscar_prontuario_financeiro_por_lista_codpacs(lista_codpacs)

    return render_template("prontuario_financeiro.html",
                           cpf=cpf_original,
                           registros=registros)


@app.route("/prontuario_completo/<cpf_original>")
def prontuario_completo(cpf_original):
    cpf_limpo = ''.join(filter(str.isdigit, cpf_original))

    paciente, codpac, atendimentos, internacoes = montar_prontuario_completo(cpf_limpo)

    if not paciente:
        return render_template("erro.html",
                               mensagem=f"Nenhum paciente encontrado com CPF {cpf_original} para prontuário completo."
                               ), 404

    return render_template("prontuario.html",
                           paciente=paciente,
                           codpac=codpac,
                           atendimentos=atendimentos,
                           internacoes=internacoes,
                           cpf=cpf_original)


# ============================================================
# MAIN
# ============================================================
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)