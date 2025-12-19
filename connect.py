import sys
import vertexai
from vertexai.generative_models import GenerativeModel, GenerationConfig

PROJECT_ID = "gen-lang-client-0562200518"
LOCATION = "us-central1"

# ✅ ONLY real, published Vertex AI models
MODEL_NAME = "gemini-2.0-flash-001"
# Optional higher quality:
# MODEL_NAME = "gemini-1.5-pro-002"

def main():
    prompt_in = sys.stdin.read().strip()

    vertexai.init(project=PROJECT_ID, location=LOCATION)

    model = GenerativeModel(MODEL_NAME)

    cfg = GenerationConfig(
        temperature=0.0,
        top_p=1.0,
        max_output_tokens=512
    )

    final_prompt = f"""
Return ONLY a single PostGIS SQL SELECT query.
No explanations. No acknowledgements. No markdown.
The first non-whitespace character must be S in SELECT.

{prompt_in}
""".strip()

    try:
        resp = model.generate_content(final_prompt, generation_config=cfg)
        print(resp.text.strip())
    except Exception as e:
        # Critical for QGIS tools
        print(f"-- LLM ERROR: {e}", file=sys.stderr)
        sys.exit(1)

if __name__ == "__main__":
    main()
