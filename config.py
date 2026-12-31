import os
from dotenv import load_dotenv

# Muat variabel dari file .env (jika tersedia)
load_dotenv()


class Config:
    """
    Konfigurasi utama aplikasi.
    Semua nilai diambil dari environment variable (.env atau Docker Compose).
    """

    # Flask
    SECRET_KEY = os.getenv("SECRET_KEY")
    DEBUG = os.getenv("DEBUG", "false").lower() in ("1", "true", "yes")

    # Database (gunakan URL tunggal)
    DATABASE_URL = os.getenv("DATABASE_URL")

    # WhatsApp API
    WA_API_URL = os.getenv("WA_API_URL")

    # MikroTik Router Admin
    ROUTER_ADMIN_BASE_URL = os.getenv("ROUTER_ADMIN_BASE_URL")
    ROUTER_ADMIN_USER = os.getenv("ROUTER_ADMIN_USER")
    ROUTER_ADMIN_PASSWORD = os.getenv("ROUTER_ADMIN_PASSWORD")

    # WireGuard tunnel between the Router Admin and reseller routers
    WIREGUARD_INTERFACE = os.getenv("WIREGUARD_INTERFACE", "wg-antarrouter")
    WIREGUARD_SERVER_ADDRESS = os.getenv("WIREGUARD_SERVER_ADDRESS", "10.255.255.1")
    WIREGUARD_SERVER_ENDPOINT = os.getenv("WIREGUARD_SERVER_ENDPOINT", "203.190.43.51:51820")
    WIREGUARD_SERVER_PUBLIC_KEY = os.getenv(
        "WIREGUARD_SERVER_PUBLIC_KEY", "4o7TeZBqbF5IC6De2TU4oT+W3MRBsFK1M/CzZmio2z0="
    )

    # Admin Panel
    ADMIN_USERNAME = os.getenv("ADMIN_USERNAME")
    ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD")

    # Opsi tambahan
    LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
    TIMEZONE = os.getenv("TIMEZONE", "Asia/Jakarta")
    ITEMS_PER_PAGE = int(os.getenv("ITEMS_PER_PAGE", "20"))
