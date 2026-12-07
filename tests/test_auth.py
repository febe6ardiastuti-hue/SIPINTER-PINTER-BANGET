import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from datetime import date

import database as db
from streamlit.testing.v1 import AppTest


ROOT = Path(__file__).resolve().parents[1]
APP_PATH = ROOT / "app.py"
SOURCE_DB_PATH = ROOT / "perpustakaan.db"
LIBRARY_TABLES = ("buku", "peminjam", "transaksi", "pengaturan")


class AuthenticationTests(unittest.TestCase):
    def setUp(self):
        self.original_db_path = db.DB_PATH
        self.temp_dir = tempfile.TemporaryDirectory()
        self.test_db_path = Path(self.temp_dir.name) / "perpustakaan.db"
        shutil.copy2(SOURCE_DB_PATH, self.test_db_path)
        db.DB_PATH = self.test_db_path
        conn = sqlite3.connect(self.test_db_path)
        try:
            conn.execute("DROP TABLE IF EXISTS pengguna")
        finally:
            conn.close()
        db.inisialisasi()

    def tearDown(self):
        db.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def test_fresh_database_initialization_handles_nested_transactions(self):
        db.DB_PATH = Path(self.temp_dir.name) / "fresh.sqlite"
        try:
            db.inisialisasi()
            self.assertGreater(
                db.q("SELECT COUNT(*) AS jumlah FROM buku")[0]["jumlah"], 0
            )
            self.assertGreater(
                db.q("SELECT COUNT(*) AS jumlah FROM peminjam")[0]["jumlah"], 0
            )
        finally:
            db.DB_PATH = self.test_db_path

    def test_password_hash_and_authentication(self):
        password = "Password Aman # 2026"
        user = db.buat_admin_awal("admin.testing", password)
        stored_hash = db.q(
            "SELECT password_hash FROM pengguna WHERE id=?", (user["id"],)
        )[0]["password_hash"]

        self.assertNotIn(password, stored_hash)
        self.assertTrue(stored_hash.startswith("pbkdf2_sha256$"))
        self.assertTrue(db.verify_password(password, stored_hash))
        self.assertFalse(db.verify_password("password salah", stored_hash))
        self.assertEqual(
            db.autentikasi_pengguna("ADMIN.TESTING", password),
            {"id": user["id"], "username": "admin.testing", "role": "admin"},
        )
        self.assertIsNone(db.autentikasi_pengguna("admin.testing", "password salah"))

    def test_password_change_and_audit(self):
        admin = db.buat_admin_awal("admin.testing", "Password Lama # 2026")
        self.assertTrue(
            db.ubah_password(
                admin["id"],
                "Password Lama # 2026",
                "Password Baru # 2026",
            )
        )
        self.assertIsNone(
            db.autentikasi_pengguna("admin.testing", "Password Lama # 2026")
        )
        self.assertIsNotNone(
            db.autentikasi_pengguna("admin.testing", "Password Baru # 2026")
        )
        audit = db.daftar_jejak_audit()
        self.assertTrue(any(row["aksi"] == "UBAH_PASSWORD" for row in audit))

    def test_cancellation_reverses_stock_and_is_audited(self):
        admin = db.buat_admin_awal("admin.testing", "Password Aman # 2026")
        petugas = db.buat_pengguna(
            "petugas.testing", "Password Petugas # 2026", "petugas", admin
        )
        kepala = db.buat_pengguna(
            "kepala.testing", "Password Kepala # 2026", "kepala", admin
        )
        anggota = None
        for kandidat in db.q("SELECT * FROM peminjam"):
            aktif = db.q(
                "SELECT 1 FROM transaksi "
                "WHERE id_peminjam=? AND status IN ('DIPINJAM','TERLAMBAT')",
                (kandidat["id"],),
            )
            if not aktif:
                anggota = kandidat
                break
        self.assertIsNotNone(anggota)
        buku = db.q("SELECT * FROM buku WHERE stok_tersedia>0 LIMIT 1")[0]
        stok_awal = buku["stok_tersedia"]

        id_trx, kode, _ = db.proses_peminjaman(
            anggota["id"], buku["id"], anggota["no_whatsapp"], date.today(), admin
        )
        stok_sesudah_pinjam = db.q(
            "SELECT stok_tersedia FROM buku WHERE id=?", (buku["id"],)
        )[0]["stok_tersedia"]
        self.assertEqual(stok_sesudah_pinjam, stok_awal - 1)

        with self.assertRaises(PermissionError):
            db.batalkan_transaksi(id_trx, petugas, "Percobaan petugas")
        with self.assertRaises(PermissionError):
            db.batalkan_transaksi(id_trx, admin, "Percobaan admin")

        self.assertTrue(
            db.batalkan_transaksi(id_trx, kepala, "Kesalahan pencatatan")
        )
        transaksi = db.q("SELECT * FROM transaksi WHERE id=?", (id_trx,))[0]
        stok_sesudah_batal = db.q(
            "SELECT stok_tersedia FROM buku WHERE id=?", (buku["id"],)
        )[0]["stok_tersedia"]
        self.assertEqual(transaksi["status"], "DIBATALKAN")
        self.assertEqual(transaksi["kode_transaksi"], kode)
        self.assertEqual(transaksi["alasan_pembatalan"], "Kesalahan pencatatan")
        self.assertEqual(stok_sesudah_batal, stok_awal)
        audit = db.daftar_jejak_audit()
        self.assertTrue(
            any(
                row["aksi"] == "BATALKAN_TRANSAKSI"
                and row["id_entitas"] == id_trx
                for row in audit
            )
        )

        rekap = db.rekap_transaksi(date.today(), date.today())
        self.assertTrue(any(row["status"] == "DIBATALKAN" for row in rekap))
        laporan = db.laporan_transaksi_periode(date.today(), date.today())
        self.assertTrue(any(row["id"] == id_trx for row in laporan))

        id_returned, _, _ = db.proses_peminjaman(
            anggota["id"], buku["id"], anggota["no_whatsapp"], date.today(), admin
        )
        db.proses_pengembalian(id_returned, date.today(), admin)
        stok_setelah_kembali = db.q(
            "SELECT stok_tersedia FROM buku WHERE id=?", (buku["id"],)
        )[0]["stok_tersedia"]
        db.batalkan_transaksi(id_returned, kepala, "Koreksi nota yang sudah selesai")
        stok_setelah_batal_selesai = db.q(
            "SELECT stok_tersedia FROM buku WHERE id=?", (buku["id"],)
        )[0]["stok_tersedia"]
        self.assertEqual(stok_setelah_batal_selesai, stok_setelah_kembali)

    def test_initial_admin_can_only_be_created_once(self):
        db.buat_admin_awal("admin.testing", "Password Aman # 2026")
        with self.assertRaises(ValueError):
            db.buat_admin_awal("admin.kedua", "Password Aman # 2027")
        self.assertEqual(db.jumlah_pengguna(), 1)

    def test_auth_reset_is_applied_once_without_removing_library_data(self):
        admin = db.buat_admin_awal("admin.testing", "Password Aman # 2026")
        db.buat_sesi_pengguna(admin["id"])
        conn = sqlite3.connect(self.test_db_path)
        try:
            conn.execute("DELETE FROM migrasi_autentikasi")
            conn.commit()
        finally:
            conn.close()

        jumlah_buku = db.q("SELECT COUNT(*) AS jumlah FROM buku")[0]["jumlah"]
        db.inisialisasi()
        self.assertEqual(db.jumlah_pengguna(), 0)
        self.assertEqual(db.daftar_jejak_audit(), [])
        self.assertEqual(
            db.q("SELECT COUNT(*) AS jumlah FROM sesi_pengguna")[0]["jumlah"], 0
        )
        self.assertEqual(
            db.q("SELECT COUNT(*) AS jumlah FROM buku")[0]["jumlah"], jumlah_buku
        )

        db.buat_admin_awal("admin.testing", "Password Aman # 2026")
        db.inisialisasi()
        self.assertEqual(db.jumlah_pengguna(), 1)

    def test_single_active_session_timeout_and_account_deactivation(self):
        admin = db.buat_admin_awal("admin.testing", "Password Aman # 2026")
        petugas = db.buat_pengguna(
            "petugas.testing", "Password Petugas # 2026", "petugas", admin
        )

        sesi_lama = db.buat_sesi_pengguna(petugas["id"])
        sesi_baru = db.buat_sesi_pengguna(petugas["id"])
        self.assertFalse(
            db.perbarui_sesi_pengguna(petugas["id"], sesi_lama)
        )
        self.assertTrue(
            db.perbarui_sesi_pengguna(petugas["id"], sesi_baru)
        )
        self.assertFalse(
            db.perbarui_sesi_pengguna(
                petugas["id"], sesi_baru, waktu_sekarang=10**12
            )
        )

        sesi_aktif = db.buat_sesi_pengguna(petugas["id"])
        self.assertTrue(db.atur_status_pengguna(petugas["id"], False, admin))
        self.assertIsNone(
            db.autentikasi_pengguna("petugas.testing", "Password Petugas # 2026")
        )
        self.assertFalse(
            db.perbarui_sesi_pengguna(petugas["id"], sesi_aktif)
        )
        self.assertTrue(db.atur_status_pengguna(petugas["id"], True, admin))

    def test_admin_can_reset_another_users_password_and_revoke_session(self):
        admin = db.buat_admin_awal("admin.testing", "Password Aman # 2026")
        petugas = db.buat_pengguna(
            "petugas.testing", "Password Petugas # 2026", "petugas", admin
        )
        token = db.buat_sesi_pengguna(petugas["id"])

        self.assertTrue(
            db.reset_password_pengguna(
                petugas["id"], "Password Reset # 2026", admin
            )
        )
        self.assertFalse(db.perbarui_sesi_pengguna(petugas["id"], token))
        self.assertIsNone(
            db.autentikasi_pengguna("petugas.testing", "Password Petugas # 2026")
        )
        self.assertIsNotNone(
            db.autentikasi_pengguna("petugas.testing", "Password Reset # 2026")
        )

    def test_admin_can_delete_user_and_audit_history_is_preserved(self):
        admin = db.buat_admin_awal("admin.testing", "Password Aman # 2026")
        petugas = db.buat_pengguna(
            "petugas.testing", "Password Petugas # 2026", "petugas", admin
        )
        audit_id = db.catat_jejak_audit(
            petugas["id"],
            petugas["username"],
            "AKSI_UJI",
            "pengguna",
            petugas["id"],
            "Jejak sebelum akun dihapus.",
        )

        with self.assertRaises(PermissionError):
            db.hapus_pengguna(petugas["id"], petugas)
        with self.assertRaises(ValueError):
            db.hapus_pengguna(admin["id"], admin)

        app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
        app.text_input(key="login_username").set_value("admin.testing")
        app.text_input(key="login_password").set_value("Password Aman # 2026")
        app.form_submit_button[0].click().run()
        app.button(key="nav_Pengguna").click().run()
        app.button(key=f"hapus_pengguna_{petugas['id']}").click().run()
        app.button(key="konfirmasi_hapus_pengguna_ya").click().run()

        self.assertEqual(
            db.q("SELECT COUNT(*) AS jumlah FROM pengguna WHERE id=?", (petugas["id"],))[0]["jumlah"],
            0,
        )
        jejak_lama = db.q("SELECT * FROM jejak_audit WHERE id=?", (audit_id,))[0]
        self.assertIsNone(jejak_lama["id_pengguna"])
        self.assertEqual(jejak_lama["username"], petugas["username"])
        jejak_hapus = db.q(
            "SELECT * FROM jejak_audit WHERE aksi='HAPUS_PENGGUNA' AND id_entitas=?",
            (petugas["id"],),
        )[0]
        self.assertEqual(jejak_hapus["id_pengguna"], admin["id"])
        self.assertEqual(jejak_hapus["username"], admin["username"])

    def test_legacy_database_migration_preserves_library_data(self):
        conn = sqlite3.connect(self.test_db_path)
        try:
            conn.execute("DROP TABLE pengguna")
            before = {
                table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in LIBRARY_TABLES
            }
        finally:
            conn.close()

        db.inisialisasi()

        after = {
            table: db.q(f"SELECT COUNT(*) AS jumlah FROM {table}")[0]["jumlah"]
            for table in LIBRARY_TABLES
        }
        self.assertEqual(after, before)
        self.assertEqual(db.jumlah_pengguna(), 0)

    def test_legacy_role_schema_is_migrated_without_losing_users(self):
        conn = sqlite3.connect(self.test_db_path)
        try:
            conn.execute("DROP TABLE pengguna")
            conn.execute(
                """CREATE TABLE pengguna (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL COLLATE NOCASE UNIQUE,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL CHECK (role IN ('admin','petugas')),
                    dibuat_pada TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    aktif INTEGER NOT NULL DEFAULT 1 CHECK (aktif IN (0,1)))"""
            )
            conn.execute(
                "INSERT INTO pengguna (username,password_hash,role) VALUES (?,?,?)",
                ("admin.lama", db.hash_password("Password Lama # 2026"), "admin"),
            )
            conn.commit()
        finally:
            conn.close()

        db.inisialisasi()

        akun = db.q("SELECT * FROM pengguna")[0]
        self.assertEqual(akun["username"], "admin.lama")
        self.assertEqual(akun["role"], "admin")
        self.assertIsNotNone(
            db.autentikasi_pengguna("admin.lama", "Password Lama # 2026")
        )
        kepala = db.buat_pengguna(
            "kepala.testing", "Password Kepala # 2026", "kepala", dict(akun)
        )
        self.assertEqual(kepala["role"], "kepala")

    def test_login_logout_and_sessions_are_isolated(self):
        admin = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
        self.assertFalse(admin.exception)
        self.assertFalse(any(button.key == "nav_dash" for button in admin.button))
        self.assertTrue(any(item.label == "Username" for item in admin.text_input))

        admin.text_input(key="setup_username").set_value("admin.testing")
        admin.text_input(key="setup_password").set_value("Password Aman # 2026")
        admin.text_input(key="setup_password_confirmation").set_value(
            "Password Aman # 2026"
        )
        admin.form_submit_button[0].click().run()
        self.assertEqual(admin.session_state["pengguna_login"]["role"], "admin")

        admin.button(key="nav_Pengguna").click().run()
        admin.text_input(key="user_new_username").set_value("petugas.testing")
        admin.text_input(key="user_new_password").set_value("Password Petugas # 2026")
        admin.text_input(key="user_new_password_confirmation").set_value(
            "Password Petugas # 2026"
        )
        admin.form_submit_button[0].click().run()
        self.assertEqual(db.jumlah_pengguna(), 2)

        petugas = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
        self.assertFalse(petugas.exception)
        self.assertFalse(any(button.key == "nav_dash" for button in petugas.button))
        petugas.text_input(key="login_username").set_value("petugas.testing")
        petugas.text_input(key="login_password").set_value("password salah")
        petugas.form_submit_button[0].click().run()
        self.assertIsNone(petugas.session_state.get("pengguna_login"))
        self.assertFalse(any(button.key == "nav_dash" for button in petugas.button))
        self.assertTrue(any("Username atau password salah" in item.value for item in petugas.error))

        petugas.text_input(key="login_password").set_value("Password Petugas # 2026")
        petugas.form_submit_button[0].click().run()
        self.assertEqual(petugas.session_state["pengguna_login"]["role"], "petugas")
        self.assertTrue(any(button.key == "nav_dash" for button in petugas.button))
        self.assertFalse(any(button.key == "nav_Pengguna" for button in petugas.button))

        petugas.session_state["halaman"] = "Pengguna"
        petugas.run()
        self.assertEqual(petugas.session_state["halaman"], "Dashboard")
        self.assertFalse(any(title.value == "Pengelolaan Pengguna" for title in petugas.title))

        admin.button(key="logout_button").click().run()
        self.assertIsNone(admin.session_state.get("pengguna_login"))
        self.assertFalse(any(button.key == "nav_dash" for button in admin.button))
        self.assertEqual(petugas.session_state["pengguna_login"]["role"], "petugas")

        petugas.button(key="logout_button").click().run()
        self.assertIsNone(petugas.session_state.get("pengguna_login"))
        self.assertFalse(any(button.key == "nav_dash" for button in petugas.button))


if __name__ == "__main__":
    unittest.main()
