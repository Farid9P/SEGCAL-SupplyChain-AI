import os
import subprocess
import sys
import webbrowser
from pathlib import Path
from threading import Timer

BASE_DIR = Path(__file__).resolve().parent


def ejecutar(comando):
    print(f"\n▶ Ejecutando: {' '.join(comando)}")
    subprocess.run(comando, cwd=BASE_DIR, check=True)


def main():
    os.chdir(BASE_DIR)

    # 1. Instalar dependencias si se pasa --instalar o si falta uvicorn/fastapi
    try:
        import fastapi  # noqa: F401
        import uvicorn  # noqa: F401
    except ImportError:
        print("Instalando dependencias de requirements.txt...")
        ejecutar([sys.executable, "-m", "pip", "install", "-r", "requirements.txt"])

    # 2. Verificar archivo .env
    env_file = BASE_DIR / ".env"
    env_example = BASE_DIR / ".env.example"
    if not env_file.exists() and env_example.exists():
        env_file.write_text(env_example.read_text(encoding="utf-8"), encoding="utf-8")
        print("⚠ Se creó .env desde .env.example. Revisa tu clave de OpenAI si es necesario.")

    # 3. Cargar datos de prueba (seed) si no existe la base de datos SQLite local
    db_files = list(BASE_DIR.glob("*.db")) + list((BASE_DIR / "db").glob("*.db"))
    if not db_files and (BASE_DIR / "db" / "seed.py").exists():
        print("Cargando datos iniciales con db/seed.py...")
        try:
            ejecutar([sys.executable, "-m", "db.seed"])
        except subprocess.CalledProcessError:
            print("⚠ No se pudo ejecutar db.seed automáticamente (puede que ya esté inicializada o use otra ruta).")

    # 4. Abrir el navegador automáticamente tras 2 segundos
    url = "http://localhost:8000"
    Timer(2.0, lambda: webbrowser.open(url)).start()

    # 5. Iniciar servidor FastAPI con recarga automática al editar código
    print(f"\n🚀 Iniciando Agente de Logística en {url} (Presiona Ctrl+C para detener)\n")
    ejecutar([
        sys.executable,
        "-m",
        "uvicorn",
        "backend.main:app",
        "--host",
        "127.0.0.1",
        "--port",
        "8000",
        "--reload",
    ])


if __name__ == "__main__":
    main()