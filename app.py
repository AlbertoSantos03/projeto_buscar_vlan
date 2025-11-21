import os, re, csv, io, sqlite3
from datetime import datetime
from typing import Dict, Tuple, List, Any, Optional
from flask import Flask, request, jsonify, g, Response, render_template

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
DB_PATH = os.path.join(BASE_DIR, "backups.db")

app = Flask(__name__, template_folder="templates", static_folder="static")

# ------------------ DB ------------------
def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db

@app.teardown_appcontext
def close_db(exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()

def init_db():
    db = get_db()
    db.executescript("""
        PRAGMA foreign_keys = ON;

        CREATE TABLE IF NOT EXISTS backups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            filename TEXT,
            uploaded_at TEXT NOT NULL,
            content TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS onu_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            backup_id INTEGER NOT NULL,
            slot INTEGER NOT NULL,
            port INTEGER NOT NULL,       -- PON da OLT
            uni_port INTEGER,            -- porta/UNI da ONU (segundo p)
            onu_id INTEGER NOT NULL,
            vlan_mode TEXT,
            vlan_id INTEGER,
            serial TEXT,
            onu_type TEXT,
            FOREIGN KEY (backup_id) REFERENCES backups(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS ix_onu_items_backup ON onu_items(backup_id);
        CREATE INDEX IF NOT EXISTS ix_onu_items_key ON onu_items(slot, port, onu_id);
        CREATE INDEX IF NOT EXISTS ix_onu_items_serial ON onu_items(serial);
    """)
    db.commit()

with app.app_context():
    init_db()

# ------------------ PARSE ------------------
def expand_onu_list(spec: str) -> List[int]:
    out = []
    for part in spec.split(','):
        part = part.strip()
        if not part:
            continue
        if '-' in part:
            a, b = part.split('-', 1)
            out.extend(range(int(a), int(b) + 1))
        else:
            out.append(int(part))
    return out

def parse_vlan_lines(text: str) -> List[Dict[str, Any]]:
    """
    Lê linhas `set ep ... vlan_m ...` e devolve:
      - slot
      - port (PON da OLT, primeiro p após sl)
      - uni_port (porta/UNI da ONU, segundo p depois do 'o')
      - onu_id
      - vlan_mode (TAG, TRA, ...)
      - vlan_id  (lista ou única)
    Exemplo:
      set ep sl 1 p 3 o 9 p 1 serv 1 vlan_m tra 7 33024 1539
        -> slot=1, port=3, uni_port=1, onu_id=9, vlan_mode=TRA, vlan_id=1539
    """
    items: List[Dict[str, Any]] = []

    for raw in text.splitlines():
        line = raw.strip()
        if not line or "set ep" not in line:
            continue

        tokens = line.split()

        # SLOT e PON
        m_sp = re.search(r"\bsl\s+(\d+)\s+p\s+(\d+)", line)
        if not m_sp:
            continue
        slot = int(m_sp.group(1))
        pon = int(m_sp.group(2))

        # Lista de ONUs
        m_o = re.search(r"\bo\s+([0-9,\-\s]+)", line)
        if not m_o:
            continue
        onu_ids = expand_onu_list(m_o.group(1).strip())

        # Porta UNI (segundo p depois do 'o')
        tail_after_o = line[m_o.end():]
        m_uni = re.search(r"\bp\s+(\d+)", tail_after_o)
        uni_port = int(m_uni.group(1)) if m_uni else None

        # Modo VLAN
        m_mode = re.search(r"\bvlan_m\s+([A-Za-z]+)", line, re.IGNORECASE)
        vlan_mode = m_mode.group(1).upper() if m_mode else None

        # VLANs
        m_vlans = re.search(r"([0-9]+\s*(?:,\s*[0-9]+\s*)+)\s*$", line)
        if m_vlans:
            vlan_ids = [int(x.strip()) for x in m_vlans.group(1).split(",")]
        else:
            last = tokens[-1]
            if re.fullmatch(r"\d+", last):
                vlan_ids = [int(last)]
            elif re.fullmatch(r"\d+(?:,\d+)+", last):
                vlan_ids = [int(x) for x in last.split(",")]
            else:
                continue

        if len(onu_ids) != len(vlan_ids):
            continue

        for oid, vid in zip(onu_ids, vlan_ids):
            items.append({
                "slot": slot,
                "port": pon,
                "uni_port": uni_port,
                "onu_id": oid,
                "vlan_mode": vlan_mode,
                "vlan_id": vid,
            })

    return items


def parse_serial_lines(text: str) -> Dict[Tuple[int,int,int], Dict[str, Any]]:
    """
    Lê linhas `set autho sl X p Y ... o Z phy SERIAL`
    Indexa por (slot, port, onu_id).
    """
    mapping: Dict[Tuple[int,int,int], Dict[str, Any]] = {}

    rgx = re.compile(
        r'\bset\s+autho\s+sl\s+(\d+)\s+p\s+(\d+)'
        r'(?:.*?\bty\s+([A-Za-z0-9\-]+))?'   # type opcional
        r'(?:.*?\bo\s+(\d+))'                # onu_id
        r'(?:.*?\bphy\s+([A-Za-z0-9]+))',    # serial
        re.IGNORECASE
    )

    for raw in text.splitlines():
        line = raw.strip()
        if not line or "set autho" not in line:
            continue
        m = rgx.search(line)
        if not m:
            continue
        slot = int(m.group(1))
        port = int(m.group(2))
        ty = m.group(3) or None
        onu_id = int(m.group(4))
        serial = m.group(5)
        mapping[(slot, port, onu_id)] = {"serial": serial, "type": ty}

    return mapping

from collections import defaultdict

def explode_items(text: str) -> List[Dict[str, Any]]:
    """
    Junta VLAN (TAG/TRA/...) com SERIAL:

    - Agrupa VLANs por (slot, port=PON, onu_id)
    - Se houver várias VLANs para a mesma ONU:
        * prefere vlan_mode == 'TRA'
        * senão usa a primeira
    - Carrega também uni_port
    - Só entra ONU com set autho (serial).
    """
    vlan_items = parse_vlan_lines(text)
    serial_map = parse_serial_lines(text)

    groups: Dict[Tuple[int,int,int], List[Dict[str, Any]]] = defaultdict(list)
    for it in vlan_items:
        key = (it["slot"], it["port"], it["onu_id"])
        groups[key].append(it)

    out: List[Dict[str, Any]] = []

    for key, lst in groups.items():
        slot, port, onu_id = key
        extra = serial_map.get(key)
        if not extra:
            continue

        # escolhe TRA se existir, senão primeira
        chosen = None
        for it in lst:
            if (it.get("vlan_mode") or "").upper() == "TRA":
                chosen = it
                break
        if chosen is None:
            chosen = lst[0]

        out.append({
            "slot": slot,
            "port": port,
            "uni_port": chosen.get("uni_port"),
            "onu_id": onu_id,
            "vlan_mode": (chosen.get("vlan_mode") or "").upper(),
            "vlan_id": chosen.get("vlan_id"),
            "serial": extra.get("serial"),
            "onu_type": extra.get("type"),
        })

    return out


# ------------------ DB OPS ------------------
def insert_backup(db, filename: Optional[str], content: str) -> int:
    cur = db.execute(
        "INSERT INTO backups (filename, uploaded_at, content) VALUES (?, ?, ?)",
        (filename, datetime.utcnow().isoformat(timespec="seconds") + "Z", content)
    )
    db.commit()
    return cur.lastrowid

def insert_items(db, backup_id: int, items: List[Dict[str, Any]]) -> int:
    if not items:
        return 0
    cur = db.executemany(
        """INSERT INTO onu_items
           (backup_id, slot, port, uni_port, onu_id, vlan_mode, vlan_id, serial, onu_type)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (backup_id,
             it["slot"],
             it["port"],
             it.get("uni_port"),
             it["onu_id"],
             it.get("vlan_mode"),
             it.get("vlan_id"),
             it.get("serial"),
             it.get("onu_type"))
            for it in items
        ]
    )
    db.commit()
    return cur.rowcount if cur.rowcount is not None else len(items)

# ------------------ FILTROS ------------------
def _filters_sql(params):
    where = []
    args = []

    if params.get("slot") is not None:
        where.append("slot = ?")
        args.append(int(params["slot"]))
    if params.get("port") is not None:
        where.append("port = ?")
        args.append(int(params["port"]))
    if params.get("onu_id") is not None:
        where.append("onu_id = ?")
        args.append(int(params["onu_id"]))

    # serial exato (case-insensitive)
    if params.get("serial"):
        where.append("serial = ? COLLATE NOCASE")
        args.append(params["serial"].strip())

    # serial contendo (case-insensitive)
    if params.get("serial_like"):
        val = params["serial_like"].strip()
        val = val.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where.append("serial LIKE ? ESCAPE '\\' COLLATE NOCASE")
        args.append(f"%{val}%")

    if params.get("vlan_id") is not None:
        where.append("vlan_id = ?")
        args.append(int(params["vlan_id"]))

    return where, args

# ------------------ API ------------------
@app.route("/upload", methods=["POST"])
def upload():
    if "file" not in request.files:
        return jsonify({"erro": "Envie arquivo em 'file' (multipart/form-data)."}), 400
    f = request.files["file"]
    data = f.read().decode(errors="ignore")
    db = get_db()
    backup_id = insert_backup(db, f.filename, data)
    items = explode_items(data)
    n = insert_items(db, backup_id, items)
    return jsonify({"backup_id": backup_id, "filename": f.filename, "itens_inseridos": n})

@app.route("/backups", methods=["GET"])
def list_backups():
    rows = get_db().execute(
        "SELECT id, filename, uploaded_at, length(content) AS size FROM backups ORDER BY id DESC"
    ).fetchall()
    return jsonify([dict(r) for r in rows])

@app.route("/backups/<int:backup_id>/reparse", methods=["POST"])
def reparse_backup(backup_id):
    db = get_db()
    b = db.execute("SELECT content FROM backups WHERE id=?", (backup_id,)).fetchone()
    if not b:
        return jsonify({"erro": "Backup não encontrado."}), 404
    db.execute("DELETE FROM onu_items WHERE backup_id=?", (backup_id,))
    items = explode_items(b["content"])
    n = insert_items(db, backup_id, items)
    return jsonify({"backup_id": backup_id, "itens_inseridos": n})

@app.route("/items", methods=["GET"])
def list_items():
    """
    Lista itens com filtros flexíveis:
      - slot
      - port
      - onu_id
      - serial        (exato, case-insensitive)
      - serial_like   (contém, case-insensitive)  -> usado pela "Busca parcial"
      - vlan_id
      - cidade        (filtra pelo nome do arquivo de backup: backups.filename)
    """
    params = request.args
    where, args = _filters_sql(params)

    cidade = params.get("cidade")
    if cidade:
        where.append("b.filename LIKE ?")
        args.append(f"%{cidade.strip()}%")

    sql = """
        SELECT
            oi.id,
            oi.backup_id,
            oi.slot,
            oi.port,
            oi.uni_port,
            oi.onu_id,
            oi.vlan_mode,
            oi.vlan_id,
            oi.serial,
            oi.onu_type,
            b.filename AS cidade
        FROM onu_items oi
        JOIN backups b ON b.id = oi.backup_id
    """

    if where:
        sql += " WHERE " + " AND ".join(where)

    sql += " ORDER BY oi.slot, oi.port, oi.onu_id"

    rows = get_db().execute(sql, args).fetchall()

    out = []
    for r in rows:
        d = dict(r)          # mantém: slot, port, uni_port, onu_id, vlan_mode, vlan_id, serial...
        d["cidade"] = r["cidade"]  # garante que 'cidade' esteja presente
        out.append(d)

    return jsonify(out)


@app.route("/items.csv", methods=["GET"])
def export_csv():
    where, args = _filters_sql(request.args)
    sql = ("SELECT backup_id, slot, port, uni_port, onu_id, vlan_mode, vlan_id, serial, onu_type "
           "FROM onu_items")
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY slot, port, onu_id"
    rows = get_db().execute(sql, args).fetchall()
    output = io.StringIO()
    w = csv.writer(output)
    w.writerow(["backup_id","slot","port","uni_port","onu_id","vlan_mode","vlan_id","serial","onu_type"])
    for r in rows:
        w.writerow([
            r["backup_id"], r["slot"], r["port"], r["uni_port"], r["onu_id"],
            r["vlan_mode"], r["vlan_id"], r["serial"], r["onu_type"]
        ])
    output.seek(0)
    return Response(output.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=items.csv"})

# ------------------ UI (se tiver templates/index.html) ------------------
@app.route("/")
def serve_index():
    try:
        return render_template("index.html")
    except Exception:
        return jsonify({"ok": True, "msg": "API ONUs/VLAN. Use /items, /upload, /backups."})

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)
