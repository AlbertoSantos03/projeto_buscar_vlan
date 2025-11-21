import sqlite3
import os
import re

DB_PATH = "onuvlan.db"      # nome do seu banco
BACKUP_DIR = "backups"      # pasta onde estão os arquivos de backup


def parse_onu_list(olist_str):
    """
    Converte '2,9,42-43,68-69' -> [2,9,42,43,68,69]
    """
    ids = []
    for part in olist_str.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start, end = part.split("-")
            for x in range(int(start), int(end) + 1):
                ids.append(x)
        else:
            ids.append(int(part))
    return ids


def main():
    # Conecta (ou cria) o banco
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    # Cria tabela e índices se não existirem
    cur.execute("""
    CREATE TABLE IF NOT EXISTS items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        slot       INTEGER,
        pon        INTEGER,
        onu_id     INTEGER,
        porta      INTEGER,
        serv_num   INTEGER,
        modo_vlan  TEXT,
        vlan       INTEGER,
        serial     TEXT,
        cidade     TEXT,
        backup_nome TEXT
    );
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_items_serial ON items(serial);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_items_serial_cidade ON items(serial, cidade);")
    conn.commit()

    # Percorre todos os arquivos da pasta de backup
    for filename in os.listdir(BACKUP_DIR):
        caminho = os.path.join(BACKUP_DIR, filename)

        # Ignora diretórios, só pega arquivos
        if not os.path.isfile(caminho):
            continue

        # Exemplo: 'sobral_20251112' -> cidade = 'sobral'
        # Se seu arquivo for '172.16.84.106_20251112', você pode definir uma cidade fixa
        # ou adaptar essa lógica depois.
        cidade = filename.split("_")[0]
        backup_nome = filename

        print(f"Importando {caminho} (cidade={cidade})")

        with open(caminho, "r") as f:
            for linha in f:
                linha = linha.strip()
                if not linha:
                    continue

                # ----- 1) Trata linhas 'set ep ...' -----
                if linha.startswith("set ep"):
                    # Exemplo:
                    # set ep sl 1 p 1 o 2,9,13,42-43 ... p 1 serv num 1.
                    m = re.search(
                        r"set ep sl (\d+)\s+p (\d+)\s+o ([0-9,\-\s]+).*?p (\d+)\s+serv(?: num)? (\d+)",
                        linha
                    )
                    if not m:
                        # Se não casar, mostra pra você ajustar depois
                        print("   [AVISO] Linha 'set ep' não casou com regex:", linha)
                        continue

                    slot = int(m.group(1))
                    pon = int(m.group(2))
                    onu_list_str = m.group(3)
                    porta = int(m.group(4))
                    serv_num = int(m.group(5))

                    onu_ids = parse_onu_list(onu_list_str)

                    for onu_id in onu_ids:
                        cur.execute("""
                            INSERT INTO items (
                                slot, pon, onu_id, porta, serv_num, cidade, backup_nome
                            ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """, (slot, pon, onu_id, porta, serv_num, cidade, backup_nome))

                # ----- 2) Trata linhas 'set autho ...' -----
                elif linha.startswith("set autho"):
                    # Exemplo:
                    # set autho sl 1 p 1 ty 5506-04-F1 o 1 phy FHTT06041a70 pas null .
                    m = re.search(
                        r"set autho sl (\d+)\s+p (\d+)\s+ty ([^\s]+)\s+o (\d+)\s+phy ([0-9A-Za-z]+)",
                        linha
                    )
                    if not m:
                        print("   [AVISO] Linha 'set autho' não casou com regex:", linha)
                        continue

                    slot = int(m.group(1))
                    pon = int(m.group(2))
                    # ty_modelo = m.group(3)  # se quiser usar depois
                    onu_id = int(m.group(4))
                    serial = m.group(5)

                    # Tenta atualizar o registro já criado a partir do 'set ep'
                    cur.execute("""
                        UPDATE items
                        SET serial = ?
                        WHERE slot = ? AND pon = ? AND onu_id = ? AND cidade = ? AND backup_nome = ?
                    """, (serial, slot, pon, onu_id, cidade, backup_nome))

                    if cur.rowcount == 0:
                        # Se não encontrou, insere um novo
                        cur.execute("""
                            INSERT INTO items (
                                slot, pon, onu_id, serial, cidade, backup_nome
                            ) VALUES (?, ?, ?, ?, ?, ?)
                        """, (slot, pon, onu_id, serial, cidade, backup_nome))

        conn.commit()

    conn.close()
    print("Importação finalizada.")


if __name__ == "__main__":
    main()
