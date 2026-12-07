"""database.py — Skema, data statis (master), dan aturan bisnis SIPINTER."""
import hashlib
import hmac
import random
import secrets
import sqlite3
import re
import time
from pathlib import Path
from datetime import date, datetime, timedelta

from master_data import BUKU_MASTER, PEMINJAM_MASTER

DB_PATH = Path(__file__).resolve().parent / "perpustakaan.db"
PASSWORD_HASH_ITERATIONS = 600_000
PASSWORD_MIN_LENGTH = 12
SESSION_TIMEOUT_SECONDS = 30 * 60
USERNAME_PATTERN = re.compile(r"[A-Za-z0-9._-]{3,32}\Z")

# ================= DATA STATIS (MASTER BAWAAN) =================
DATA_JURUSAN_PRODI_KELAS = {
    jurusan: sorted({
        (row["program_studi"], row["kelas"])
        for row in PEMINJAM_MASTER
        if row["jurusan"] == jurusan
    })
    for jurusan in sorted({row["jurusan"] for row in PEMINJAM_MASTER})
}

KATEGORI_BUKU = {
    "Fiksi & Fantasi": "FF", "Fiksi & Romansa": "FR", "Sastra Indonesia": "SI",
    "Fiksi & Sastra": "FS", "Fiksi Remaja": "FRe", "Sejarah & Budaya": "SB",
    "Sains Anak": "SA", "Pengembangan Diri": "PD", "Bisnis & Investasi": "BI",
    "Dongeng Anak": "DA", "Aktivitas Anak": "AA", "Komik & Manga": "KM",
    "Edukasi Anak": "EA", "Kuliner": "KL", "Fiksi & Thriller": "FT",
    "Fiksi Sejarah": "FSe", "Musik": "MU", "Cerita Pendek": "CP",
    "Fiksi & Keluarga": "FK", "Perjalanan & Esai": "PE", "Biografi": "BIO",
    "Horor": "HOR", "Buku Anak": "BA", "Fiksi & Petualangan": "FP",
    "Fiksi & Pendidikan": "FPe", "Fiksi Anak & Keluarga": "FAK"
}
KATEGORI_BUKU_DEFAULT = KATEGORI_BUKU.copy()

SKEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS kategori_buku (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nama_kategori TEXT NOT NULL UNIQUE,
    kode TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS penulis (
    id INTEGER PRIMARY KEY AUTOINCREMENT, nama_penulis TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS penerbit (
    id INTEGER PRIMARY KEY AUTOINCREMENT, nama_penerbit TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS pengguna (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL COLLATE NOCASE UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin','kepala','petugas')),
    aktif INTEGER NOT NULL DEFAULT 1 CHECK (aktif IN (0,1)),
    dibuat_pada TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS sesi_pengguna (
    id_pengguna INTEGER PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    dibuat_pada REAL NOT NULL,
    aktivitas_terakhir REAL NOT NULL,
    FOREIGN KEY (id_pengguna) REFERENCES pengguna(id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS migrasi_autentikasi (
    versi TEXT PRIMARY KEY,
    diterapkan_pada TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS buku (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kode_buku TEXT NOT NULL UNIQUE, isbn TEXT NOT NULL, judul TEXT NOT NULL,
    kategori TEXT NOT NULL, id_penulis INTEGER NOT NULL, id_penerbit INTEGER NOT NULL,
    tahun_terbit INTEGER NOT NULL, stok_total INTEGER NOT NULL DEFAULT 0,
    stok_tersedia INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (id_penulis) REFERENCES penulis(id),
    FOREIGN KEY (id_penerbit) REFERENCES penerbit(id));
CREATE TABLE IF NOT EXISTS peminjam (
    id INTEGER PRIMARY KEY AUTOINCREMENT, nim TEXT NOT NULL UNIQUE,
    nama TEXT NOT NULL, program_studi TEXT NOT NULL, 
    jurusan TEXT NOT NULL, kelas TEXT NOT NULL, no_whatsapp TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS transaksi (
    id INTEGER PRIMARY KEY AUTOINCREMENT, kode_transaksi TEXT NOT NULL UNIQUE,
    id_peminjam INTEGER NOT NULL, id_buku INTEGER NOT NULL,
    tanggal_pinjam TEXT NOT NULL, tanggal_tenggat TEXT NOT NULL,
    jumlah_perpanjang INTEGER NOT NULL DEFAULT 0, tanggal_kembali TEXT,
    hari_terlambat INTEGER NOT NULL DEFAULT 0, total_denda INTEGER NOT NULL DEFAULT 0,
    denda_lunas INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'DIPINJAM',
    FOREIGN KEY (id_peminjam) REFERENCES peminjam(id),
    FOREIGN KEY (id_buku) REFERENCES buku(id));
CREATE TABLE IF NOT EXISTS log_whatsapp (
    id INTEGER PRIMARY KEY AUTOINCREMENT, id_transaksi INTEGER NOT NULL,
    jenis TEXT NOT NULL, no_tujuan TEXT NOT NULL, isi_pesan TEXT NOT NULL,
    status TEXT NOT NULL, waktu_kirim TEXT NOT NULL,
    FOREIGN KEY (id_transaksi) REFERENCES transaksi(id));
CREATE TABLE IF NOT EXISTS pengaturan (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    lama_pinjam INTEGER NOT NULL DEFAULT 7,
    maks_perpanjang INTEGER NOT NULL DEFAULT 1,
    tarif_denda_per_hari INTEGER NOT NULL DEFAULT 1000,
    token_whatsapp TEXT DEFAULT '');
INSERT OR IGNORE INTO pengaturan (id) VALUES (1);
CREATE TABLE IF NOT EXISTS master_data_sync (
    sumber TEXT PRIMARY KEY, checksum TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS master_buku_ref (
    kode_sumber TEXT PRIMARY KEY,
    id_buku INTEGER NOT NULL UNIQUE,
    FOREIGN KEY (id_buku) REFERENCES buku(id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS jejak_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    id_pengguna INTEGER,
    username TEXT NOT NULL,
    aksi TEXT NOT NULL,
    entitas TEXT NOT NULL,
    id_entitas INTEGER,
    rincian TEXT,
    dibuat_pada TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (id_pengguna) REFERENCES pengguna(id));
"""

def koneksi():
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn

def inisialisasi():
    conn = koneksi()
    try:
        conn.executescript(SKEMA)
        _migrasi_pengguna_aktif(conn)
        _migrasi_role_kepala(conn)
        _migrasi_transaksi_audit(conn)
        _reset_autentikasi_lama(conn)
        _migrasi_indeks_isbn(conn)
        _sinkronkan_master_kategori(conn)
        _muat_master_data(conn)
        _sinkronkan_kode_kategori_buku(conn)
        conn.execute(
            "UPDATE transaksi SET denda_lunas=1 "
            "WHERE status='DIKEMBALIKAN'"
        )
        conn.commit()
    finally:
        conn.close()


def _migrasi_pengguna_aktif(conn):
    kolom = {
        row["name"] for row in conn.execute("PRAGMA table_info(pengguna)").fetchall()
    }
    if "aktif" not in kolom:
        conn.execute(
            "ALTER TABLE pengguna ADD COLUMN aktif INTEGER NOT NULL DEFAULT 1 "
            "CHECK (aktif IN (0,1))"
        )


def _migrasi_role_kepala(conn):
    definisi = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='pengguna'"
    ).fetchone()
    if not definisi or "'kepala'" in (definisi["sql"] or ""):
        return
    conn.commit()
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """CREATE TABLE pengguna_baru (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL COLLATE NOCASE UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('admin','kepala','petugas')),
                aktif INTEGER NOT NULL DEFAULT 1 CHECK (aktif IN (0,1)),
                dibuat_pada TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"""
        )
        conn.execute(
            """INSERT INTO pengguna_baru
               (id,username,password_hash,role,aktif,dibuat_pada)
               SELECT id,username,password_hash,role,aktif,dibuat_pada
               FROM pengguna"""
        )
        conn.execute("DROP TABLE pengguna")
        conn.execute("ALTER TABLE pengguna_baru RENAME TO pengguna")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys=ON")


def _reset_autentikasi_lama(conn):
    versi = "reset_autentikasi_v1"
    if conn.execute(
        "SELECT 1 FROM migrasi_autentikasi WHERE versi=?", (versi,)
    ).fetchone():
        return

    conn.execute("SAVEPOINT reset_autentikasi_lama")
    try:
        conn.execute("DELETE FROM sesi_pengguna")
        conn.execute("DELETE FROM jejak_audit")
        conn.execute(
            "UPDATE transaksi SET dibuat_oleh=NULL, dibatalkan_oleh=NULL"
        )
        conn.execute("DELETE FROM pengguna")
        conn.execute(
            "INSERT INTO migrasi_autentikasi (versi) VALUES (?)", (versi,)
        )
        conn.execute("RELEASE SAVEPOINT reset_autentikasi_lama")
    except Exception:
        conn.execute("ROLLBACK TO SAVEPOINT reset_autentikasi_lama")
        conn.execute("RELEASE SAVEPOINT reset_autentikasi_lama")
        raise


def _migrasi_transaksi_audit(conn):
    kolom = {row["name"] for row in conn.execute("PRAGMA table_info(transaksi)").fetchall()}
    migrasi = {
        "dibuat_oleh": "INTEGER",
        "dibuat_oleh_nama": "TEXT",
        "dibatalkan_oleh": "INTEGER",
        "dibatalkan_oleh_nama": "TEXT",
        "dibatalkan_pada": "TEXT",
        "alasan_pembatalan": "TEXT",
    }
    for nama, tipe in migrasi.items():
        if nama not in kolom:
            conn.execute(f"ALTER TABLE transaksi ADD COLUMN {nama} {tipe}")

    conn.execute(
        "UPDATE transaksi SET status='DIBATALKAN' "
        "WHERE status IN ('BATAL','DIBATALKAN','CANCELED','CANCELLED')"
    )


def _kode_kategori_dari_nama(nama, kode_terpakai):
    kata = re.findall(r"[A-Z0-9]+", nama.upper())
    if not kata:
        raise ValueError("Nama kategori harus mengandung huruf atau angka.")
    dasar = "".join(bagian[0] for bagian in kata)[:3]
    if len(kata) == 1:
        dasar = kata[0][:3]
    kode = dasar
    nomor = 2
    while kode in kode_terpakai:
        kode = f"{dasar}{nomor}"
        nomor += 1
    return kode


def _sinkronkan_master_kategori(conn):
    jumlah = conn.execute("SELECT COUNT(*) FROM kategori_buku").fetchone()[0]
    if jumlah == 0:
        conn.executemany(
            "INSERT INTO kategori_buku (nama_kategori,kode) VALUES (?,?)",
            KATEGORI_BUKU_DEFAULT.items(),
        )

    kode_terpakai = {
        row["kode"]
        for row in conn.execute("SELECT kode FROM kategori_buku").fetchall()
    }
    for row in conn.execute("SELECT DISTINCT kategori FROM buku").fetchall():
        nama = row["kategori"]
        if not conn.execute(
            "SELECT 1 FROM kategori_buku WHERE nama_kategori=?", (nama,)
        ).fetchone():
            conn.execute(
                "INSERT INTO kategori_buku (nama_kategori,kode) VALUES (?,?)",
                (nama, _kode_kategori_dari_nama(nama, kode_terpakai)),
            )
            kode_terpakai.add(
                conn.execute(
                    "SELECT kode FROM kategori_buku WHERE nama_kategori=?", (nama,)
                ).fetchone()["kode"]
            )

    KATEGORI_BUKU.clear()
    KATEGORI_BUKU.update({
        row["nama_kategori"]: row["kode"]
        for row in conn.execute(
            "SELECT nama_kategori,kode FROM kategori_buku ORDER BY nama_kategori"
        ).fetchall()
    })


def kode_kategori_baru(nama):
    return _kode_kategori_dari_nama(nama, set(KATEGORI_BUKU.values()))


def tambah_kategori_buku(nama):
    nama = nama.strip()
    if not nama:
        raise ValueError("Nama kategori wajib diisi.")
    kode = kode_kategori_baru(nama)
    return x(
        "INSERT INTO kategori_buku (nama_kategori,kode) VALUES (?,?)",
        (nama, kode),
    )


def ubah_kategori_buku(id_kategori, nama):
    nama = nama.strip()
    if not nama:
        raise ValueError("Nama kategori wajib diisi.")
    conn = koneksi()
    try:
        conn.execute("BEGIN IMMEDIATE")
        kategori = conn.execute(
            "SELECT nama_kategori FROM kategori_buku WHERE id=?", (id_kategori,)
        ).fetchone()
        if not kategori:
            raise ValueError("Kategori tidak ditemukan.")
        conn.execute(
            "UPDATE kategori_buku SET nama_kategori=? WHERE id=?",
            (nama, id_kategori),
        )
        conn.execute(
            "UPDATE buku SET kategori=? WHERE kategori=?",
            (nama, kategori["nama_kategori"]),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _migrasi_indeks_isbn(conn):
    unique_isbn = False
    for index in conn.execute("PRAGMA index_list(buku)").fetchall():
        if not index["unique"]:
            continue
        columns = [
            row["name"]
            for row in conn.execute(f"PRAGMA index_info('{index['name']}')").fetchall()
        ]
        if columns == ["isbn"]:
            unique_isbn = True
            break
    if not unique_isbn:
        return

    conn.commit()
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute("SAVEPOINT migrasi_indeks_isbn")
    try:
        conn.execute(
            """CREATE TABLE buku_master_new (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               kode_buku TEXT NOT NULL UNIQUE, isbn TEXT NOT NULL, judul TEXT NOT NULL,
               kategori TEXT NOT NULL, id_penulis INTEGER NOT NULL,
               id_penerbit INTEGER NOT NULL, tahun_terbit INTEGER NOT NULL,
               stok_total INTEGER NOT NULL DEFAULT 0,
               stok_tersedia INTEGER NOT NULL DEFAULT 0,
               FOREIGN KEY (id_penulis) REFERENCES penulis(id),
               FOREIGN KEY (id_penerbit) REFERENCES penerbit(id))"""
        )
        conn.execute(
            """INSERT INTO buku_master_new
               (id,kode_buku,isbn,judul,kategori,id_penulis,id_penerbit,
                tahun_terbit,stok_total,stok_tersedia)
               SELECT id,kode_buku,isbn,judul,kategori,id_penulis,id_penerbit,
                      tahun_terbit,stok_total,stok_tersedia FROM buku"""
        )
        conn.execute("DROP TABLE buku")
        conn.execute("ALTER TABLE buku_master_new RENAME TO buku")
        conn.execute("RELEASE SAVEPOINT migrasi_indeks_isbn")
    except Exception:
        conn.execute("ROLLBACK TO SAVEPOINT migrasi_indeks_isbn")
        conn.execute("RELEASE SAVEPOINT migrasi_indeks_isbn")
        raise
    finally:
        conn.execute("PRAGMA foreign_keys=ON")


def _muat_master_data(conn):
    """Isi master buku & anggota bawaan (embedded) tanpa file Excel."""
    for data in BUKU_MASTER:
        kode = data["kode"]
        mapped = conn.execute(
            "SELECT 1 FROM master_buku_ref WHERE kode_sumber=?", (kode,)
        ).fetchone()
        if mapped:
            continue
        existing = conn.execute(
            "SELECT id FROM buku WHERE kode_buku=?", (kode,)
        ).fetchone()
        if existing:
            id_buku = existing["id"]
        else:
            conn.execute(
                "INSERT OR IGNORE INTO penulis (nama_penulis) VALUES (?)",
                (data["penulis"],),
            )
            id_penulis = conn.execute(
                "SELECT id FROM penulis WHERE nama_penulis=?", (data["penulis"],)
            ).fetchone()["id"]
            conn.execute(
                "INSERT OR IGNORE INTO penerbit (nama_penerbit) VALUES (?)",
                (data["penerbit"],),
            )
            id_penerbit = conn.execute(
                "SELECT id FROM penerbit WHERE nama_penerbit=?", (data["penerbit"],)
            ).fetchone()["id"]
            stok = max(min(data["tersedia"], data["total"]), 0)
            cur = conn.execute(
                """INSERT INTO buku
                   (kode_buku, isbn, judul, kategori, id_penulis, id_penerbit,
                    tahun_terbit, stok_total, stok_tersedia)
                   VALUES (?,?,?,?,?,?,0,?,?)""",
                (f"__MASTER_{kode}__", data["isbn"], data["judul"],
                 data["kategori"], id_penulis, id_penerbit,
                 data["total"], stok),
            )
            id_buku = cur.lastrowid
        conn.execute(
            """INSERT INTO master_buku_ref (kode_sumber, id_buku) VALUES (?,?)
               ON CONFLICT(kode_sumber) DO UPDATE SET id_buku=excluded.id_buku""",
            (kode, id_buku),
        )

    for data in PEMINJAM_MASTER:
        conn.execute(
            """INSERT OR IGNORE INTO peminjam
               (nim, nama, program_studi, jurusan, kelas, no_whatsapp)
               VALUES (?,?,?,?,?,'')""",
            (data["nim"], data["nama"], data["program_studi"],
             data["jurusan"], data["kelas"]),
        )


def _sinkronkan_kode_kategori_buku(conn):
    rows = conn.execute(
        "SELECT id, kode_buku, kategori FROM buku ORDER BY id"
    ).fetchall()
    kode_terpakai = {}
    perlu_diubah = []
    for row in rows:
        prefix = KATEGORI_BUKU.get(row["kategori"], "UM")
        match = re.fullmatch(rf"{re.escape(prefix)}-(\d{{3}})", row["kode_buku"])
        if match:
            kode_terpakai.setdefault(prefix, set()).add(int(match.group(1)))
        else:
            perlu_diubah.append((row["id"], prefix))

    if not perlu_diubah:
        return

    conn.execute("SAVEPOINT sinkronkan_kode_kategori_buku")
    try:
        for id_buku, _ in perlu_diubah:
            conn.execute(
                "UPDATE buku SET kode_buku=? WHERE id=?",
                (f"__MIGRASI_KODE_{id_buku}__", id_buku),
            )

        nomor_berikutnya = {}
        for id_buku, prefix in perlu_diubah:
            nomor = nomor_berikutnya.get(prefix, 1)
            while nomor in kode_terpakai.setdefault(prefix, set()):
                nomor += 1
            conn.execute(
                "UPDATE buku SET kode_buku=? WHERE id=?",
                (f"{prefix}-{nomor:03d}", id_buku),
            )
            kode_terpakai[prefix].add(nomor)
            nomor_berikutnya[prefix] = nomor + 1
        conn.execute("RELEASE SAVEPOINT sinkronkan_kode_kategori_buku")
    except Exception:
        conn.execute("ROLLBACK TO SAVEPOINT sinkronkan_kode_kategori_buku")
        conn.execute("RELEASE SAVEPOINT sinkronkan_kode_kategori_buku")
        raise


def q(sql, params=()):
    conn = koneksi()
    rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    conn.close()
    return rows


def _validasi_username(username):
    if not isinstance(username, str) or not USERNAME_PATTERN.fullmatch(username.strip()):
        raise ValueError(
            "Username harus 3-32 karakter: huruf, angka, titik, garis bawah, atau tanda hubung."
        )
    return username.strip()


def hash_password(password):
    if not isinstance(password, str) or len(password) < PASSWORD_MIN_LENGTH:
        raise ValueError(
            f"Password harus terdiri dari minimal {PASSWORD_MIN_LENGTH} karakter."
        )
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PASSWORD_HASH_ITERATIONS,
    )
    return (
        f"pbkdf2_sha256${PASSWORD_HASH_ITERATIONS}"
        f"${salt.hex()}${digest.hex()}"
    )


def verify_password(password, encoded_hash):
    if not isinstance(password, str) or not isinstance(encoded_hash, str):
        return False
    try:
        algorithm, rounds_text, salt_hex, digest_hex = encoded_hash.split("$")
        rounds = int(rounds_text)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
    except (ValueError, TypeError):
        return False
    if (
        algorithm != "pbkdf2_sha256"
        or not 100_000 <= rounds <= 2_000_000
        or len(salt) != 16
        or len(expected) != 32
    ):
        return False
    actual = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, rounds,
    )
    return hmac.compare_digest(actual, expected)


def _catat_jejak_audit_conn(
    conn, id_pengguna, username, aksi, entitas, id_entitas=None, rincian=""
):
    conn.execute(
        """INSERT INTO jejak_audit
           (id_pengguna,username,aksi,entitas,id_entitas,rincian,dibuat_pada)
           VALUES (?,?,?,?,?,?,?)""",
        (
            id_pengguna,
            username or "sistem",
            aksi,
            entitas,
            id_entitas,
            rincian,
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        ),
    )


def _pastikan_admin(conn, actor):
    if not isinstance(actor, dict):
        raise PermissionError("Admin yang melakukan tindakan tidak diketahui.")
    pelaku = conn.execute(
        "SELECT id,username,role,aktif FROM pengguna WHERE id=?",
        (actor.get("id"),),
    ).fetchone()
    if not pelaku or pelaku["role"] != "admin" or not pelaku["aktif"]:
        raise PermissionError("Hanya admin aktif yang dapat mengelola akun pengguna.")
    return pelaku


def _buat_pengguna(username, password, role, admin_awal=False, actor=None):
    username = _validasi_username(username)
    password_hash = hash_password(password)
    if role not in ("admin", "kepala", "petugas"):
        raise ValueError("Peran pengguna tidak valid.")

    conn = koneksi()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if admin_awal and conn.execute(
            "SELECT 1 FROM pengguna LIMIT 1"
        ).fetchone():
            raise ValueError("Admin awal sudah dibuat. Silakan masuk dengan akun yang ada.")
        if not admin_awal:
            pelaku = _pastikan_admin(conn, actor)
        cur = conn.execute(
            """INSERT INTO pengguna (username,password_hash,role)
               VALUES (?,?,?)""",
            (username, password_hash, role),
        )
        if admin_awal:
            pelaku_id, pelaku_username = cur.lastrowid, username
        else:
            pelaku_id, pelaku_username = pelaku["id"], pelaku["username"]
        _catat_jejak_audit_conn(
            conn,
            pelaku_id,
            pelaku_username,
            "BUAT_PENGGUNA",
            "pengguna",
            cur.lastrowid,
            f"Akun {username} dibuat dengan peran {role}.",
        )
        conn.commit()
        return {"id": cur.lastrowid, "username": username, "role": role}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def buat_admin_awal(username, password):
    return _buat_pengguna(username, password, "admin", admin_awal=True)


def buat_pengguna(username, password, role, actor=None):
    return _buat_pengguna(username, password, role, actor=actor)


def autentikasi_pengguna(username, password):
    if not isinstance(username, str) or not isinstance(password, str):
        return None
    username = username.strip()
    if not username:
        return None
    rows = q(
        """SELECT id,username,password_hash,role FROM pengguna
           WHERE username=? COLLATE NOCASE AND aktif=1""",
        (username,),
    )
    if not rows or not verify_password(password, rows[0]["password_hash"]):
        return None
    return {
        "id": rows[0]["id"],
        "username": rows[0]["username"],
        "role": rows[0]["role"],
    }


def jumlah_pengguna():
    return q("SELECT COUNT(*) AS jumlah FROM pengguna")[0]["jumlah"]


def daftar_pengguna():
    return q(
        "SELECT id,username,role,aktif,dibuat_pada FROM pengguna ORDER BY username"
    )


def buat_sesi_pengguna(id_pengguna):
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    sekarang = time.time()
    conn = koneksi()
    try:
        conn.execute("BEGIN IMMEDIATE")
        pengguna = conn.execute(
            "SELECT id,username,role FROM pengguna WHERE id=? AND aktif=1",
            (id_pengguna,),
        ).fetchone()
        if not pengguna:
            raise ValueError("Akun tidak aktif atau tidak ditemukan.")
        sesi_lama = conn.execute(
            "SELECT 1 FROM sesi_pengguna WHERE id_pengguna=?",
            (id_pengguna,),
        ).fetchone()
        if sesi_lama:
            conn.execute("DELETE FROM sesi_pengguna WHERE id_pengguna=?", (id_pengguna,))
            _catat_jejak_audit_conn(
                conn,
                id_pengguna,
                pengguna["username"],
                "SESI_DIGANTIKAN",
                "sesi",
                id_pengguna,
                "Sesi lama digantikan oleh login baru.",
            )
        conn.execute(
            """INSERT INTO sesi_pengguna
               (id_pengguna,token_hash,dibuat_pada,aktivitas_terakhir)
               VALUES (?,?,?,?)""",
            (id_pengguna, token_hash, sekarang, sekarang),
        )
        _catat_jejak_audit_conn(
            conn, id_pengguna, pengguna["username"], "LOGIN", "sesi", id_pengguna
        )
        conn.commit()
        return token
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def perbarui_sesi_pengguna(id_pengguna, token, waktu_sekarang=None):
    if not isinstance(token, str) or not token:
        return False
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    sekarang = time.time() if waktu_sekarang is None else float(waktu_sekarang)
    conn = koneksi()
    try:
        conn.execute("BEGIN IMMEDIATE")
        sesi = conn.execute(
            """SELECT s.aktivitas_terakhir,u.username,u.aktif
               FROM sesi_pengguna s JOIN pengguna u ON u.id=s.id_pengguna
               WHERE s.id_pengguna=? AND s.token_hash=?""",
            (id_pengguna, token_hash),
        ).fetchone()
        if not sesi:
            conn.commit()
            return False
        if not sesi["aktif"] or sekarang - sesi["aktivitas_terakhir"] >= SESSION_TIMEOUT_SECONDS:
            conn.execute(
                "DELETE FROM sesi_pengguna WHERE id_pengguna=? AND token_hash=?",
                (id_pengguna, token_hash),
            )
            if sesi["aktif"]:
                _catat_jejak_audit_conn(
                    conn,
                    id_pengguna,
                    sesi["username"],
                    "SESI_KEDALUWARSA",
                    "sesi",
                    id_pengguna,
                    "Sesi berakhir karena tidak ada aktivitas selama 30 menit.",
                )
            conn.commit()
            return False
        conn.execute(
            """UPDATE sesi_pengguna SET aktivitas_terakhir=?
               WHERE id_pengguna=? AND token_hash=?""",
            (sekarang, id_pengguna, token_hash),
        )
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def akhiri_sesi_pengguna(token):
    if not isinstance(token, str) or not token:
        return False
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    conn = koneksi()
    try:
        conn.execute("BEGIN IMMEDIATE")
        pengguna = conn.execute(
            """SELECT u.id,u.username FROM sesi_pengguna s
               JOIN pengguna u ON u.id=s.id_pengguna WHERE s.token_hash=?""",
            (token_hash,),
        ).fetchone()
        if not pengguna:
            conn.commit()
            return False
        conn.execute(
            "DELETE FROM sesi_pengguna WHERE id_pengguna=? AND token_hash=?",
            (pengguna["id"], token_hash),
        )
        _catat_jejak_audit_conn(
            conn, pengguna["id"], pengguna["username"], "LOGOUT", "sesi", pengguna["id"]
        )
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ubah_password(id_pengguna, password_lama, password_baru):
    hash_baru = hash_password(password_baru)
    conn = koneksi()
    try:
        conn.execute("BEGIN IMMEDIATE")
        pengguna = conn.execute(
            """SELECT id,username,password_hash FROM pengguna
               WHERE id=? AND aktif=1""",
            (id_pengguna,),
        ).fetchone()
        if not pengguna:
            raise ValueError("Pengguna tidak aktif atau tidak ditemukan.")
        if not verify_password(password_lama, pengguna["password_hash"]):
            raise ValueError("Password lama tidak sesuai.")
        conn.execute(
            "UPDATE pengguna SET password_hash=? WHERE id=?",
            (hash_baru, id_pengguna),
        )
        conn.execute("DELETE FROM sesi_pengguna WHERE id_pengguna=?", (id_pengguna,))
        _catat_jejak_audit_conn(
            conn,
            id_pengguna,
            pengguna["username"],
            "UBAH_PASSWORD",
            "pengguna",
            id_pengguna,
            "Password pengguna diperbarui.",
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return True


def reset_password_pengguna(id_pengguna, password_baru, actor):
    password_hash = hash_password(password_baru)
    conn = koneksi()
    try:
        conn.execute("BEGIN IMMEDIATE")
        pelaku = _pastikan_admin(conn, actor)
        target = conn.execute(
            "SELECT id,username FROM pengguna WHERE id=?", (id_pengguna,)
        ).fetchone()
        if not target:
            raise ValueError("Pengguna tidak ditemukan.")
        conn.execute(
            "UPDATE pengguna SET password_hash=? WHERE id=?",
            (password_hash, id_pengguna),
        )
        conn.execute("DELETE FROM sesi_pengguna WHERE id_pengguna=?", (id_pengguna,))
        _catat_jejak_audit_conn(
            conn,
            pelaku["id"],
            pelaku["username"],
            "RESET_PASSWORD",
            "pengguna",
            id_pengguna,
            f"Password akun {target['username']} direset oleh admin.",
        )
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def atur_status_pengguna(id_pengguna, aktif, actor):
    if not isinstance(aktif, bool):
        raise ValueError("Status akun tidak valid.")
    conn = koneksi()
    try:
        conn.execute("BEGIN IMMEDIATE")
        pelaku = _pastikan_admin(conn, actor)
        target = conn.execute(
            "SELECT id,username,role,aktif FROM pengguna WHERE id=?",
            (id_pengguna,),
        ).fetchone()
        if not target:
            raise ValueError("Pengguna tidak ditemukan.")
        if pelaku["id"] == id_pengguna and not aktif:
            raise ValueError("Admin tidak dapat menonaktifkan akun sendiri.")
        if target["role"] == "admin" and target["aktif"] and not aktif:
            admin_aktif = conn.execute(
                "SELECT COUNT(*) FROM pengguna WHERE role='admin' AND aktif=1"
            ).fetchone()[0]
            if admin_aktif <= 1:
                raise ValueError("Admin aktif terakhir tidak dapat dinonaktifkan.")
        conn.execute(
            "UPDATE pengguna SET aktif=? WHERE id=?", (int(aktif), id_pengguna)
        )
        if not aktif:
            conn.execute("DELETE FROM sesi_pengguna WHERE id_pengguna=?", (id_pengguna,))
        aksi = "AKTIFKAN_PENGGUNA" if aktif else "NONAKTIFKAN_PENGGUNA"
        status = "diaktifkan" if aktif else "dinonaktifkan"
        _catat_jejak_audit_conn(
            conn,
            pelaku["id"],
            pelaku["username"],
            aksi,
            "pengguna",
            id_pengguna,
            f"Akun {target['username']} {status}.",
        )
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def catat_jejak_audit(id_pengguna, username, aksi, entitas, id_entitas=None, rincian=""):
    return x(
        """INSERT INTO jejak_audit
           (id_pengguna,username,aksi,entitas,id_entitas,rincian,dibuat_pada)
           VALUES (?,?,?,?,?,?,?)""",
        (
            id_pengguna,
            username or "sistem",
            aksi,
            entitas,
            id_entitas,
            rincian,
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        ),
    )


def daftar_jejak_audit(limit=500):
    return q(
        """SELECT * FROM jejak_audit
           ORDER BY id DESC LIMIT ?""",
        (limit,),
    )


def hapus_pengguna(id_pengguna, actor=None):
    if not isinstance(actor, dict):
        raise PermissionError("Pengguna yang menghapus akun tidak diketahui.")

    conn = koneksi()
    try:
        conn.execute("BEGIN IMMEDIATE")
        pelaku = _pastikan_admin(conn, actor)
        if pelaku["id"] == id_pengguna:
            raise ValueError("Akun yang sedang digunakan tidak dapat dihapus.")

        target = conn.execute(
            "SELECT id,username,role FROM pengguna WHERE id=?",
            (id_pengguna,),
        ).fetchone()
        if not target:
            raise ValueError("Pengguna tidak ditemukan.")
        if target["role"] == "admin":
            jumlah_admin = conn.execute(
                "SELECT COUNT(*) FROM pengguna WHERE role='admin'"
            ).fetchone()[0]
            if jumlah_admin <= 1:
                raise ValueError("Admin terakhir tidak dapat dihapus.")

        conn.execute(
            "UPDATE jejak_audit SET id_pengguna=NULL WHERE id_pengguna=?",
            (id_pengguna,),
        )
        conn.execute("DELETE FROM pengguna WHERE id=?", (id_pengguna,))
        conn.execute(
            """INSERT INTO jejak_audit
               (id_pengguna,username,aksi,entitas,id_entitas,rincian,dibuat_pada)
               VALUES (?,?,?,?,?,?,?)""",
            (
                pelaku["id"],
                pelaku["username"],
                "HAPUS_PENGGUNA",
                "pengguna",
                id_pengguna,
                f"Akun {target['username']} dihapus.",
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def batalkan_transaksi(id_transaksi, actor=None, alasan=""):
    if not isinstance(actor, dict):
        raise PermissionError("Pengguna yang melakukan pembatalan tidak diketahui.")
    if actor.get("role") != "kepala":
        raise PermissionError("Hanya kepala perpustakaan yang dapat membatalkan transaksi.")
    alasan = str(alasan or "").strip()
    if not alasan:
        raise ValueError("Alasan pembatalan wajib diisi.")

    conn = koneksi()
    try:
        conn.execute("BEGIN IMMEDIATE")
        transaksi = conn.execute(
            "SELECT * FROM transaksi WHERE id=?",
            (id_transaksi,),
        ).fetchone()
        if not transaksi:
            raise ValueError("Transaksi tidak ditemukan.")
        if transaksi["status"] == "DIBATALKAN":
            raise ValueError("Transaksi sudah dibatalkan.")
        if transaksi["status"] not in ("DIPINJAM", "TERLAMBAT", "DIKEMBALIKAN"):
            raise ValueError("Status transaksi tidak dapat dibatalkan.")

        if transaksi["status"] in ("DIPINJAM", "TERLAMBAT"):
            cur = conn.execute(
                "UPDATE buku SET stok_tersedia=stok_tersedia+1 "
                "WHERE id=? AND stok_tersedia<stok_total",
                (transaksi["id_buku"],),
            )
            if cur.rowcount != 1:
                raise ValueError("Stok buku tidak dapat dipulihkan.")
        conn.execute(
            """UPDATE transaksi SET status='DIBATALKAN',
               dibatalkan_oleh=?, dibatalkan_oleh_nama=?,
               dibatalkan_pada=?, alasan_pembatalan=?,
               hari_terlambat=0, total_denda=0, denda_lunas=0
               WHERE id=?""",
            (
                actor.get("id"),
                actor.get("username"),
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                alasan,
                id_transaksi,
            ),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    catat_jejak_audit(
        actor.get("id"),
        actor.get("username"),
        "BATALKAN_TRANSAKSI",
        "transaksi",
        id_transaksi,
        alasan,
    )
    return True


# Alias Bahasa Inggris untuk integrasi dan pengujian API.
cancel_transaction = batalkan_transaksi


def jumlah_transaksi():
    return q("SELECT COUNT(*) AS n FROM transaksi")[0]["n"]


def buat_data_demo(hari_ini=None):
    """Isi transaksi contoh dari master buku & anggota untuk demo.

    Idempoten: tidak melakukan apa pun bila tabel transaksi sudah berisi data.
    """
    hari_ini = hari_ini or date.today()
    conn = koneksi()
    dibuat = 0
    try:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT COUNT(*) FROM transaksi").fetchone()[0]:
            conn.rollback()
            return 0
        anggota = [
            row["id"] for row in conn.execute("SELECT id FROM peminjam ORDER BY id")
        ]
        buku_tersedia = [
            row["id"]
            for row in conn.execute(
                "SELECT id FROM buku WHERE stok_tersedia > 0 ORDER BY id"
            )
        ]
        setting = conn.execute(
            "SELECT lama_pinjam, tarif_denda_per_hari FROM pengaturan WHERE id=1"
        ).fetchone()
        if not anggota or not buku_tersedia or not setting:
            conn.rollback()
            return 0

        rng = random.Random(42)
        lama_pinjam = max(int(setting["lama_pinjam"]), 1)
        tarif = int(setting["tarif_denda_per_hari"])

        def kode_untuk(tanggal):
            prefix = f"TRX-{tanggal.strftime('%Y%m%d')}-"
            row = conn.execute(
                "SELECT kode_transaksi FROM transaksi "
                "WHERE kode_transaksi LIKE ? ORDER BY id DESC LIMIT 1",
                (prefix + "%",),
            ).fetchone()
            urut = int(row["kode_transaksi"].split("-")[-1]) + 1 if row else 1
            return f"{prefix}{urut:03d}"

        def tambah(id_peminjam, id_buku, pinjam, tenggat, kembali, status,
                   hari_terlambat, total_denda, denda_lunas):
            nonlocal dibuat
            conn.execute(
                """INSERT INTO transaksi
                   (kode_transaksi, id_peminjam, id_buku, tanggal_pinjam,
                    tanggal_tenggat, tanggal_kembali, hari_terlambat,
                    total_denda, denda_lunas, status, dibuat_oleh_nama)
                   VALUES (?,?,?,?,?,?,?,?,?,?,'demo')""",
                (kode_untuk(pinjam), id_peminjam, id_buku, str(pinjam),
                 str(tenggat), str(kembali) if kembali else None,
                 hari_terlambat, total_denda, denda_lunas, status),
            )
            dibuat += 1

        jumlah_aktif = min(7, len(anggota), len(buku_tersedia))
        anggota_aktif = rng.sample(anggota, jumlah_aktif)
        for urutan, (id_peminjam, id_buku) in enumerate(
            zip(anggota_aktif, rng.sample(buku_tersedia, jumlah_aktif))
        ):
            if urutan < 3:
                pinjam = hari_ini - timedelta(
                    days=rng.randint(lama_pinjam + 2, lama_pinjam + 9)
                )
                tenggat = pinjam + timedelta(days=lama_pinjam)
                telat = (hari_ini - tenggat).days
                tambah(id_peminjam, id_buku, pinjam, tenggat, None,
                       "TERLAMBAT", telat, telat * tarif, 0)
            else:
                pinjam = hari_ini - timedelta(
                    days=rng.randint(0, max(lama_pinjam - 3, 1))
                )
                tenggat = pinjam + timedelta(days=lama_pinjam)
                tambah(id_peminjam, id_buku, pinjam, tenggat, None,
                       "DIPINJAM", 0, 0, 0)
            conn.execute(
                "UPDATE buku SET stok_tersedia=stok_tersedia-1 "
                "WHERE id=? AND stok_tersedia>0",
                (id_buku,),
            )
            conn.execute(
                "UPDATE peminjam SET no_whatsapp=? "
                "WHERE id=? AND COALESCE(no_whatsapp,'')=''",
                (f"62812{rng.randint(10_000_000, 99_999_999)}", id_peminjam),
            )

        for urutan in range(8):
            id_peminjam = rng.choice(anggota)
            pinjam = hari_ini - timedelta(days=rng.randint(10, 29))
            tenggat = pinjam + timedelta(days=lama_pinjam)
            if urutan < 2 and tenggat < hari_ini:
                kembali = min(
                    tenggat + timedelta(days=rng.randint(1, 4)), hari_ini
                )
                telat = (kembali - tenggat).days
                tambah(id_peminjam, rng.choice(buku_tersedia), pinjam, tenggat,
                       kembali, "DIKEMBALIKAN", telat, telat * tarif, 1)
            else:
                kembali = max(
                    tenggat - timedelta(days=rng.randint(0, 2)),
                    pinjam + timedelta(days=1),
                )
                tambah(id_peminjam, rng.choice(buku_tersedia), pinjam, tenggat,
                       kembali, "DIKEMBALIKAN", 0, 0, 1)

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return dibuat


def rekap_transaksi(tanggal_mulai=None, tanggal_selesai=None):
    params = []
    filter_tanggal = ""
    if tanggal_mulai:
        filter_tanggal += " AND t.tanggal_pinjam >= ?"
        params.append(str(tanggal_mulai))
    if tanggal_selesai:
        filter_tanggal += " AND t.tanggal_pinjam <= ?"
        params.append(str(tanggal_selesai))

    baris = q(
        f"""SELECT t.status, COUNT(*) AS jumlah,
                   COALESCE(SUM(t.total_denda),0) AS total_denda
            FROM transaksi t
            WHERE 1=1 {filter_tanggal}
            GROUP BY t.status
            ORDER BY t.status""",
        params,
    )
    return baris


def laporan_transaksi_periode(tanggal_mulai, tanggal_selesai):
    return q(
        """SELECT t.*, p.nama AS nama_peminjam, p.nim,
                  b.kode_buku, b.judul
           FROM transaksi t
           JOIN peminjam p ON p.id=t.id_peminjam
           JOIN buku b ON b.id=t.id_buku
           WHERE t.tanggal_pinjam BETWEEN ? AND ?
           ORDER BY t.tanggal_pinjam DESC, t.id DESC""",
        (str(tanggal_mulai), str(tanggal_selesai)),
    )


def x(sql, params=()):
    conn = koneksi()
    cur = conn.execute(sql, params)
    conn.commit()
    last = cur.lastrowid
    conn.close()
    return last

def pengaturan():
    return q("SELECT * FROM pengaturan WHERE id=1")[0]

def proses_peminjaman(id_peminjam, id_buku, no_whatsapp, hari_ini, actor=None):
    conn = koneksi()
    try:
        conn.execute("BEGIN IMMEDIATE")
        aktif = conn.execute(
            "SELECT kode_transaksi FROM transaksi WHERE id_peminjam=? AND status IN ('DIPINJAM','TERLAMBAT')",
            (id_peminjam,),
        ).fetchone()
        if aktif:
            raise ValueError(
                f"Anggota masih memiliki pinjaman aktif ({aktif['kode_transaksi']})."
            )
        anggota = conn.execute(
            "SELECT id FROM peminjam WHERE id=?", (id_peminjam,)
        ).fetchone()
        buku = conn.execute(
            "SELECT stok_tersedia FROM buku WHERE id=?", (id_buku,)
        ).fetchone()
        if not anggota:
            raise ValueError("Data anggota tidak ditemukan.")
        if not buku or buku["stok_tersedia"] < 1:
            raise ValueError("Buku yang dipilih sudah tidak tersedia.")

        setting = conn.execute(
            "SELECT lama_pinjam FROM pengaturan WHERE id=1"
        ).fetchone()
        tenggat = hari_ini + timedelta(days=setting["lama_pinjam"])
        prefix = f"TRX-{hari_ini.strftime('%Y%m%d')}-"
        row = conn.execute(
            "SELECT kode_transaksi FROM transaksi WHERE kode_transaksi LIKE ? ORDER BY id DESC LIMIT 1",
            (prefix + "%",),
        ).fetchone()
        urut = int(row["kode_transaksi"].split("-")[-1]) + 1 if row else 1
        kode = f"{prefix}{urut:03d}"
        cur = conn.execute(
            """INSERT INTO transaksi (kode_transaksi,id_peminjam,id_buku,
               tanggal_pinjam,tanggal_tenggat,status,dibuat_oleh,dibuat_oleh_nama)
               VALUES (?,?,?,?,?,?,?,?)""",
            (
                kode, id_peminjam, id_buku, str(hari_ini), str(tenggat),
                "DIPINJAM",
                actor.get("id") if actor else None,
                actor.get("username") if actor else "sistem",
            ),
        )
        cur_id = cur.lastrowid
        stok = conn.execute(
            "UPDATE buku SET stok_tersedia=stok_tersedia-1 WHERE id=? AND stok_tersedia>0",
            (id_buku,),
        )
        if stok.rowcount != 1:
            raise ValueError("Buku yang dipilih sudah tidak tersedia.")
        conn.execute(
            "UPDATE peminjam SET no_whatsapp=? WHERE id=?",
            (no_whatsapp, id_peminjam),
        )
        conn.commit()
        if actor:
            catat_jejak_audit(
                actor.get("id"), actor.get("username"),
                "BUAT_TRANSAKSI", "transaksi", cur_id,
                f"Peminjaman {kode}",
            )
        return cur_id, kode, tenggat
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def proses_pengembalian(id_transaksi, hari_ini, actor=None):
    conn = koneksi()
    try:
        conn.execute("BEGIN IMMEDIATE")
        transaksi = conn.execute(
            """SELECT t.*, b.id AS buku_id FROM transaksi t
               JOIN buku b ON b.id=t.id_buku
               WHERE t.id=? AND t.status IN ('DIPINJAM','TERLAMBAT')""",
            (id_transaksi,),
        ).fetchone()
        if not transaksi:
            raise ValueError("Transaksi tidak ditemukan atau sudah selesai.")

        setting = conn.execute(
            "SELECT tarif_denda_per_hari FROM pengaturan WHERE id=1"
        ).fetchone()
        tenggat = datetime.strptime(
            transaksi["tanggal_tenggat"], "%Y-%m-%d"
        ).date()
        hari_terlambat = max((hari_ini - tenggat).days, 0)
        total_denda = hari_terlambat * setting["tarif_denda_per_hari"]
        conn.execute(
            """UPDATE transaksi SET tanggal_kembali=?, hari_terlambat=?,
               total_denda=?, denda_lunas=1, status='DIKEMBALIKAN' WHERE id=?""",
            (str(hari_ini), hari_terlambat, total_denda, id_transaksi),
        )
        conn.execute(
            "UPDATE buku SET stok_tersedia=stok_tersedia+1 WHERE id=?",
            (transaksi["buku_id"],),
        )
        conn.commit()
        if actor:
            catat_jejak_audit(
                actor.get("id"), actor.get("username"),
                "BUAT_PENGEMBALIAN", "transaksi", id_transaksi,
                f"Pengembalian transaksi {transaksi['kode_transaksi']}",
            )
        return hari_terlambat, total_denda
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def validasi_nim(nim):
    return isinstance(nim, str) and re.fullmatch(r"[0-9]{8}", nim) is not None

def validasi_wa(nomor):
    return isinstance(nomor, str) and re.fullmatch(r"62[0-9]{8,13}", nomor) is not None

def refresh_status():
    tarif = pengaturan()["tarif_denda_per_hari"]
    today = date.today()
    for t in q("SELECT * FROM transaksi WHERE status IN ('DIPINJAM','TERLAMBAT')"):
        tenggat = datetime.strptime(t["tanggal_tenggat"], "%Y-%m-%d").date()
        if today > tenggat:
            telat = (today - tenggat).days
            x("UPDATE transaksi SET status='TERLAMBAT',hari_terlambat=?,total_denda=? WHERE id=?",
              (telat, telat * tarif, t["id"]))
        else:
            x("UPDATE transaksi SET status='DIPINJAM',hari_terlambat=0,total_denda=0 WHERE id=?",
              (t["id"],))

def hitung_denda(t):
    if t["status"] == "DIKEMBALIKAN":
        return t["hari_terlambat"], t["total_denda"]
    tenggat = datetime.strptime(t["tanggal_tenggat"], "%Y-%m-%d").date()
    today = date.today()
    if today > tenggat:
        telat = (today - tenggat).days
        return telat, telat * pengaturan()["tarif_denda_per_hari"]
    return 0, 0

def cek_boleh_pinjam(id_peminjam):
    aktif = q("SELECT * FROM transaksi WHERE id_peminjam=? AND status IN ('DIPINJAM','TERLAMBAT')", (id_peminjam,))
    if aktif:
        t = aktif[0]
        return False, f"Gagal: Mahasiswa masih memiliki pinjaman aktif ({t['kode_transaksi']}). Harap kembalikan buku terlebih dahulu."
    
    return True, ""

def kode_transaksi_baru():
    prefix = f"TRX-{date.today().strftime('%Y%m%d')}-"
    rows = q("SELECT kode_transaksi FROM transaksi WHERE kode_transaksi LIKE ? ORDER BY id DESC LIMIT 1", (prefix + "%",))
    urut = int(rows[0]["kode_transaksi"].split("-")[-1]) + 1 if rows else 1
    return f"{prefix}{urut:03d}"

def generate_kode_buku(kategori):
    kode_kat = KATEGORI_BUKU.get(kategori, "UM")
    rows = q(
        "SELECT kode_buku FROM buku WHERE kode_buku LIKE ?",
        (f"{kode_kat}-%",),
    )
    nomor_terpakai = []
    for row in rows:
        prefix, separator, nomor = row["kode_buku"].rpartition("-")
        if prefix == kode_kat and separator and nomor.isdigit():
            nomor_terpakai.append(int(nomor))
    urut = max(nomor_terpakai, default=0) + 1
    return f"{kode_kat}-{urut:03d}"