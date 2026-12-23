"""Arranque del Agente de Mantenimiento en el equipo local."""
from mantenimiento.web import crear_app

if __name__ == "__main__":
    app = crear_app()
    interprete = app.extensions["mantenimiento_ia"]
    modo = {"openai": "OpenAI", "gemini": "Gemini"}[interprete.modo] if interprete else "reglas"
    print(f"Mantenimiento SEGCAL · http://127.0.0.1:{app.config['PUERTO']} · Chat: {modo}", flush=True)
    app.run(host="127.0.0.1", port=app.config["PUERTO"], debug=False, load_dotenv=False)
