# blueprints/auth_reseller.py

from __future__ import annotations

import requests
import base64
import ipaddress
from requests.auth import HTTPBasicAuth

from flask import (
    Blueprint,
    request,
    session,
    redirect,
    url_for,
    current_app,
    has_app_context,
)

from config import Config


import db
from app import render_terminal_page

bp = Blueprint("auth_reseller", __name__)


# ======================================================================
# Helper untuk komunikasi dengan Router Admin (router pusat)
# ======================================================================

def _router_admin_request(
    method: str,
    path: str,
    json_body: dict | None = None,
    timeout: int = 8,
) -> dict | str | None:
    """
    Helper panggilan REST ke Router Admin (router pusat).

    Prioritas sumber config:
    1. current_app.config (jika ada Flask app context)
    2. Config.* (dari .env / environment)
    """

    base_url = None
    admin_user = None
    admin_pass = None

    # 1) Kalau dipanggil dari dalam Flask, pakai config app dulu
    if has_app_context():
        base_url = current_app.config.get("ROUTER_ADMIN_BASE_URL")
        admin_user = current_app.config.get("ROUTER_ADMIN_USER")
        admin_pass = current_app.config.get("ROUTER_ADMIN_PASSWORD")

    # 2) Fallback ke Config (env/.env) untuk cron / script biasa
    if not base_url:
        base_url = getattr(Config, "ROUTER_ADMIN_BASE_URL", None)
    if not admin_user:
        admin_user = getattr(Config, "ROUTER_ADMIN_USER", None)
    if not admin_pass:
        admin_pass = getattr(Config, "ROUTER_ADMIN_PASSWORD", None)

    if not base_url:
        raise RuntimeError("ROUTER_ADMIN_BASE_URL belum diset di config/env.")
    if not admin_user or not admin_pass:
        raise RuntimeError("ROUTER_ADMIN_USER/ROUTER_ADMIN_PASSWORD belum diset.")

    # pastikan path diawali '/'
    if not path.startswith("/"):
        path = "/" + path

    url = base_url.rstrip("/") + path

    resp = requests.request(
        method=method.upper(),
        url=url,
        auth=HTTPBasicAuth(admin_user, admin_pass),
        json=json_body,
        timeout=timeout,
    )

    if not resp.ok:
        raise RuntimeError(f"Router Admin error HTTP {resp.status_code}: {resp.text}")

    text = resp.text.strip()
    if text == "":
        return None

    try:
        return resp.json()
    except Exception:
        return text



def _validate_wireguard_public_key(value: str) -> str:
    key = value.strip()
    try:
        raw = base64.b64decode(key, validate=True)
    except Exception as exc:
        raise ValueError("Public key WireGuard tidak valid.") from exc
    if len(raw) != 32:
        raise ValueError("Public key WireGuard harus berisi 32 byte.")
    return key


def _wireguard_peers() -> list[dict]:
    data = _router_admin_request("GET", "/interface/wireguard/peers")
    if data is None:
        return []
    if isinstance(data, dict):
        return [data]
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    return []


def _create_wireguard_peer(username: str, public_key: str) -> str:
    """Register a reseller WireGuard peer and return its tunnel IP."""
    public_key = _validate_wireguard_public_key(public_key)
    peers = _wireguard_peers()
    comment = f"billing:{username}"

    for peer in peers:
        if peer.get("comment") == comment:
            if peer.get("public-key") == public_key:
                allowed = str(peer.get("allowed-address") or "").split(",")[0].strip()
                return str(ipaddress.ip_interface(allowed).ip)
            raise RuntimeError("Peer WireGuard untuk reseller ini sudah ada dengan public key berbeda.")
        if peer.get("public-key") == public_key:
            raise RuntimeError("Public key WireGuard ini sudah dipakai peer lain.")

    used = set()
    for peer in peers:
        for item in str(peer.get("allowed-address") or "").split(","):
            try:
                ip = ipaddress.ip_interface(item.strip()).ip
                if ip in ipaddress.ip_network("10.255.255.0/24"):
                    used.add(ip)
            except ValueError:
                continue

    tunnel_ip = next((ipaddress.ip_address(f"10.255.255.{n}") for n in range(3, 255)
                      if ipaddress.ip_address(f"10.255.255.{n}") not in used), None)
    if tunnel_ip is None:
        raise RuntimeError("Tidak ada alamat WireGuard reseller yang tersedia.")

    _router_admin_request(
        "PUT", "/interface/wireguard/peers",
        json_body={
            "interface": Config.WIREGUARD_INTERFACE,
            "public-key": public_key,
            "allowed-address": f"{tunnel_ip}/32",
            "comment": comment,
        },
    )
    return str(tunnel_ip)


def _delete_wireguard_peer(public_key: str) -> None:
    for peer in _wireguard_peers():
        if peer.get("public-key") == public_key and peer.get(".id"):
            _router_admin_request("DELETE", f"/interface/wireguard/peers/{peer['.id']}")
            return


def _wireguard_client_script(username: str, password: str, router_ip: str) -> str:
    endpoint_host, endpoint_port = Config.WIREGUARD_SERVER_ENDPOINT.rsplit(":", 1)
    return f'''# Jalankan sekali di terminal MikroTik reseller.
:if ([:len [/user find where name="{username}"]] = 0) do={{ /user add name="{username}" password="{password}" group=full comment="billing" }}
:local wgId [/interface/wireguard find where name="wg-antarrouter"]
:if ([:len $wgId] = 0) do={{ :set wgId [/interface/wireguard find where name="wg-billing"] }}
:if ([:len $wgId] = 0) do={{ :set wgId [/interface/wireguard add name="wg-antarrouter"] }} else={{ /interface/wireguard set $wgId name="wg-antarrouter" }}
:if ([:len [/ip/address find where interface="wg-antarrouter" and address="{router_ip}/32"]] = 0) do={{ /ip/address add address="{router_ip}/32" interface="wg-antarrouter" comment="billing WireGuard" }}
:local peerId [/interface/wireguard/peers find where interface="wg-antarrouter" and comment="billing server"]
:if ([:len $peerId] = 0) do={{ /interface/wireguard/peers add interface="wg-antarrouter" public-key="{Config.WIREGUARD_SERVER_PUBLIC_KEY}" endpoint-address="{endpoint_host}" endpoint-port={endpoint_port} allowed-address="{Config.WIREGUARD_SERVER_ADDRESS}/32" persistent-keepalive=25s comment="billing server" }} else={{ /interface/wireguard/peers set $peerId public-key="{Config.WIREGUARD_SERVER_PUBLIC_KEY}" endpoint-address="{endpoint_host}" endpoint-port={endpoint_port} allowed-address="{Config.WIREGUARD_SERVER_ADDRESS}/32" persistent-keepalive=25s }}
:local routeId [/ip/route find where dst-address="{Config.WIREGUARD_SERVER_ADDRESS}/32" and comment="billing WireGuard"]
:if ([:len $routeId] = 0) do={{ /ip/route add dst-address="{Config.WIREGUARD_SERVER_ADDRESS}/32" gateway="wg-antarrouter" comment="billing WireGuard" }} else={{ /ip/route set $routeId gateway="wg-antarrouter" }}
:if ([:len [/ip/firewall/filter find where comment="billing WireGuard API"]] = 0) do={{ /ip/firewall/filter add chain=input action=accept in-interface="wg-antarrouter" protocol=tcp dst-port=80 comment="billing WireGuard API" place-before=0 }}
'''



def _get_router_ip_for_reseller(username: str) -> str | None:
    """Get a reseller tunnel IP from its RouterOS WireGuard peer."""
    try:
        data = _wireguard_peers()
    except Exception as e:
        print(f"[RouterAdmin] gagal ambil WireGuard peers: {e}")
        return None

    if data is None:
        return None

    for row in data:
        if row.get("comment") != f"billing:{username}":
            continue
        addr = str(row.get("allowed-address") or "").split(",")[0].strip()
        try:
            ip = str(ipaddress.ip_interface(addr).ip)
            print(f"[RouterAdmin] IP WireGuard untuk {username} = {ip}")
            return ip
        except ValueError:
            return None

    # Tidak ketemu entry dengan name = username
    return None



# ======================================================================
# Route: Registrasi Reseller
# ======================================================================

@bp.route("/register", methods=["GET", "POST"]) 
def register():
    """
    Registrasi reseller baru (tanpa input router IP).
    """
    error: str | None = None
    success: str | None = None

    username = ""
    display_name = ""
    wa_number = ""
    email = ""
    public_key = ""
    wg_script = None

    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = (request.form.get("password") or "").strip()
        display_name = (request.form.get("display_name") or "").strip()
        wa_number = (request.form.get("wa_number") or "").strip()
        email = (request.form.get("email") or "").strip()
        public_key = (request.form.get("public_key") or "").strip()

        # Validasi dasar
        if not username or not password or not public_key:
            error = "Username, password, dan public key WireGuard wajib diisi."
        else:
            # Cek apakah username sudah ada di resellers
            existing = db.query_one(
                "SELECT id, router_password, is_active FROM resellers WHERE router_username = %(u)s",
                {"u": username},
            )
            if existing and existing["router_password"] != password:
                error = "Password salah untuk akun reseller tersebut."
            elif existing and not existing["is_active"]:
                error = "Akun reseller sedang non-aktif. Hubungi admin."
            else:
                try:
                    router_ip = _create_wireguard_peer(username, public_key)
                except Exception as e:
                    error = f"Gagal menyiapkan peer WireGuard: {e}"
                else:
                    if not existing:
                        try:
                            db.execute(
                            """
                            INSERT INTO resellers
                                (router_username, router_password, display_name,
                                 wa_number, email, is_active, created_at, updated_at)
                            VALUES
                                (%(u)s, %(p)s, %(dn)s, %(wa)s, %(em)s, TRUE, NOW(), NOW())
                            """,
                                {
                                    "u": username, "p": password,
                                    "dn": display_name or username,
                                    "wa": wa_number or None, "em": email or None,
                                },
                            )
                        except Exception as e:
                            try:
                                _delete_wireguard_peer(public_key)
                            except Exception:
                                pass
                            error = f"Gagal menyimpan reseller ke database: {e}"
                    if not error:
                        success = f"Peer WireGuard berhasil dibuat. IP tunnel router Anda: {router_ip}"
                        wg_script = _wireguard_client_script(username, password, router_ip)

    body_html = """
<div class="flex min-h-[60vh] items-center justify-center">
  <div class="w-full max-w-lg space-y-5 rounded-xl border border-slate-800 bg-slate-900/80 p-6 shadow-lg">
    <div class="space-y-1 text-center">
      <h1 class="flex items-center justify-center gap-2 text-lg font-semibold">
        <span>📝</span>
        <span>Registrasi Reseller</span>
      </h1>
      <p class="text-xs text-slate-400">
        Daftarkan akun reseller atau migrasikan akun lama ke WireGuard. Buat interface WireGuard di router terlebih dahulu, lalu masukkan public key-nya.
      </p>
    </div>

    {% if wg_script %}
      <div class="rounded-md border border-emerald-500/60 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-100 space-y-2">
        <p>Jalankan konfigurasi ini di terminal MikroTik reseller:</p>
        <textarea readonly rows="8" class="w-full rounded border border-slate-700 bg-slate-950 p-2 text-[11px] font-mono text-slate-100">{{ wg_script }}</textarea>
      </div>
    {% endif %}

    {% if error %}
      <div class="rounded-md border border-rose-500/60 bg-rose-500/10 px-3 py-2 text-xs text-rose-100">
        ⚠️ {{ error }}
      </div>
    {% endif %}

    {% if success %}
      <div class="rounded-md border border-emerald-500/60 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-100">
        ✅ {{ success }}
      </div>
    {% endif %}

    <form method="post" class="space-y-4">
      <div class="space-y-1 text-sm">
        <label class="block text-xs font-medium text-slate-300">
          👤 Username reseller
        </label>
        <input
          type="text"
          name="username"
          value="{{ username or '' }}"
          placeholder="misal: warganet"
          class="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-emerald-500 focus:outline-none focus:ring-0"
        >
      </div>

      <div class="space-y-1 text-sm">
        <label class="block text-xs font-medium text-slate-300">
          🔒 Password
        </label>
        <input
          type="password"
          name="password"
          class="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-emerald-500 focus:outline-none focus:ring-0"
        >
      </div>

      <div class="space-y-1 text-sm">
        <label class="block text-xs font-medium text-slate-300">Public key WireGuard router</label>
        <input type="text" name="public_key" value="{{ public_key or '' }}" required
          placeholder="base64 public key dari RouterOS"
          class="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-xs font-mono text-slate-100 focus:border-emerald-500 focus:outline-none">
        <p class="text-[11px] text-slate-400">Buat interface dengan <code>/interface wireguard add name=wg-antarrouter</code>, lalu ambil public key dengan <code>:put [/interface wireguard get [find name=wg-antarrouter] public-key]</code>.</p>
      </div>

      <div class="space-y-1 text-sm">
        <label class="block text-xs font-medium text-slate-300">Nama reseller (opsional)</label>
        <input
          type="text"
          name="display_name"
          value="{{ display_name or '' }}"
          placeholder="misal: Warga NET"
          class="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-emerald-500 focus:outline-none focus:ring-0"
        >
      </div>

      <div class="space-y-1 text-sm">
        <label class="block text-xs font-medium text-slate-300">
          📱 WA Number (optional)
        </label>
        <input
          type="text"
          name="wa_number"
          value="{{ wa_number or '' }}"
          placeholder="6285xxxx"
          class="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-emerald-500 focus:outline-none focus:ring-0"
        >
      </div>

      <div class="space-y-1 text-sm">
        <label class="block text-xs font-medium text-slate-300">
          📧 Email (optional)
        </label>
        <input
          type="email"
          name="email"
          value="{{ email or '' }}"
          placeholder="email@example.com"
          class="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-emerald-500 focus:outline-none focus:ring-0"
        >
      </div>

      <div class="flex flex-wrap items-center justify-between gap-2 pt-2">
        <button type="submit"
                class="inline-flex items-center gap-1 rounded-md border border-brand-500 bg-brand-500/10 px-4 py-2 text-xs font-medium text-emerald-300 hover:bg-brand-500/20">
          ✅ <span>Daftar</span>
        </button>

        <a href="{{ url_for('auth_reseller.login') }}"
           class="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-900 px-3 py-2 text-xs font-medium text-slate-200 hover:border-slate-500 hover:bg-slate-800">
          🔐 <span>Sudah punya akun</span>
        </a>
      </div>
    </form>
  </div>
</div>
    """


    return render_terminal_page(
        title="Registrasi Reseller",
        body_html=body_html,
        context={
            "error": error,
            "success": success,
            "username": username,
            "display_name": display_name,
            "wa_number": wa_number,
            "email": email,
            "public_key": public_key,
            "wg_script": wg_script,
        },
    )


# ======================================================================
# Route: Login Reseller
# ======================================================================

@bp.route("/login", methods=["GET", "POST"])
def login():
    """
    Login reseller.

    Form:
    - username = router_username
    - password = router_password

    Alur:
    1) Cek username/password ke tabel resellers.
    2) Jika cocok, minta Router Admin mengambil PPP secret:
       GET /rest/ppp/secret/<username>
    3) Ambil remote-address sebagai IP router reseller.
    4) Simpan reseller_id, router_username, router_ip ke session.
    5) Redirect ke halaman utama ("/").
    """
    if session.get("reseller_id"):
        return redirect(url_for("index"))

    error: str | None = None
    info: str | None = None
    username = ""
    wg_script: str | None = None

    # pesan kecil kalau baru selesai registrasi
    if request.args.get("registered"):
        info = "Registrasi berhasil, silakan login dengan username & password yang tadi dibuat."

    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = (request.form.get("password") or "").strip()

        if not username or not password:
            error = "Username dan password wajib diisi."
        else:
            # 1) cek ke DB
            row = db.query_one(
                """
                SELECT *
                FROM resellers
                WHERE router_username = %(u)s
                """,
                {"u": username},
            )

            if row is None:
                error = "Reseller tidak ditemukan."
            elif row["router_password"] != password:
                error = "Password salah."
            elif not row["is_active"]:
                error = "Akun reseller sedang non-aktif. Hubungi admin."
            else:
                # 2) Ambil IP router dari Router Admin
                router_ip = _get_router_ip_for_reseller(username)
                if not router_ip:
                    error = "Router belum terdaftar sebagai peer WireGuard. Buka halaman registrasi/migrasi dan masukkan public key router."

                else:
                    # 3) Set session
                    session.clear()
                    session["reseller_id"] = row["id"]
                    session["reseller_name"] = row["display_name"] or row["router_username"]
                    session["router_username"] = row["router_username"]
                    session["router_ip"] = router_ip

                    # 4) Update last_login_at
                    db.execute(
                        """
                        UPDATE resellers
                        SET last_login_at = NOW(), updated_at = NOW()
                        WHERE id = %(rid)s
                        """,
                        {"rid": row["id"]},
                    )

                    # 5) Redirect ke halaman utama (nanti bisa ke /dashboard)
                    return redirect(url_for("index"))

    body_html = """
<div class="flex min-h-[60vh] items-center justify-center">
  <div class="w-full max-w-md space-y-5 rounded-xl border border-slate-800 bg-slate-900/80 p-6 shadow-lg">
    <div class="space-y-1 text-center">
      <h1 class="flex items-center justify-center gap-2 text-lg font-semibold">
        <span>🔐</span>
        <span>Login Reseller</span>
      </h1>
      <p class="text-xs text-slate-400">
        Masuk dengan <span class="font-mono">router_username</span> dan <span class="font-mono">router_password</span> yang telah didaftarkan.
      </p>
    </div>

    {% if info %}
      <div class="rounded-md border border-emerald-500/60 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-100">
        ℹ️ {{ info }}
      </div>
    {% endif %}

    {% if error %}
      <div class="rounded-md border border-rose-500/60 bg-rose-500/10 px-3 py-2 text-xs text-rose-100">
        ⚠️ {{ error }}
      </div>
    {% endif %}

    {% if wg_script %}
      <div class="rounded-md border border-amber-500/60 bg-amber-500/10 px-3 py-2 text-xs text-amber-100 space-y-2">
        <p class="text-[11px] leading-relaxed">
          Router Anda perlu didaftarkan melalui halaman registrasi/migrasi WireGuard sebelum login.
        </p>
        <textarea readonly rows="8"
                  class="w-full rounded border border-slate-700 bg-slate-950 p-2 text-[11px] font-mono text-slate-100">
{{ wg_script }}
        </textarea>
      </div>
    {% endif %}

    <form method="post" class="space-y-4">
      <div class="space-y-1 text-sm">
        <label class="block text-xs font-medium text-slate-300">
          👤 Username
        </label>
        <input
          type="text"
          name="username"
          value="{{ username or '' }}"
          class="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-emerald-500 focus:outline-none focus:ring-0"
          placeholder="router_username"
        >
      </div>

      <div class="space-y-1 text-sm">
        <label class="block text-xs font-medium text-slate-300">
          🔒 Password
        </label>
        <input
          type="password"
          name="password"
          class="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-emerald-500 focus:outline-none focus:ring-0"
          placeholder="router_password"
        >
      </div>

      <div class="flex flex-wrap items-center justify-between gap-2 pt-2">
        <button type="submit"
                class="inline-flex items-center gap-1 rounded-md border border-brand-500 bg-brand-500/10 px-4 py-2 text-xs font-medium text-emerald-300 hover:bg-brand-500/20">
          ▶️ <span>Login</span>
        </button>

        <a href="{{ url_for('auth_reseller.register') }}"
           class="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-900 px-3 py-2 text-xs font-medium text-slate-200 hover:border-slate-500 hover:bg-slate-800">
          📝 <span>Daftar reseller baru</span>
        </a>
      </div>
    </form>
  </div>
</div>
    """


    return render_terminal_page(
        title="Login Reseller",
        body_html=body_html,
        context={
            "error": error,
            "info": info,
            "username": username,
            "wg_script": wg_script,
        },
    )



# ======================================================================
# Route: Logout
# ======================================================================

@bp.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("auth_reseller.login"))
