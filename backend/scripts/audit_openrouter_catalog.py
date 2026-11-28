import urllib.request
import json
import os
import sys

def main():
    print("--- 1. Query OpenRouter Models Catalog ---")
    url = "https://openrouter.ai/api/v1/models"
    req = urllib.request.Request(url, headers={"User-Agent": "EduNova-Audit/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        print(f"Failed to fetch models: {e}")
        return

    models = data.get("data", [])
    print(f"Total models available on OpenRouter: {len(models)}")
    
    # Check specific configured model
    target_models = ["google/gemini-3.8-flash", "google/gemini-2.5-flash", "openrouter/free"]
    for tm in target_models:
        found = [m for m in models if m["id"] == tm]
        if found:
            m = found[0]
            print(f"Model '{tm}': FOUND | Name: {m.get('name')} | Pricing: {m.get('pricing')} | Context: {m.get('context_length')}")
        else:
            print(f"Model '{tm}': NOT FOUND in exact catalog ID")

    # List gemini models
    geminis = [m for m in models if "gemini" in m["id"].lower()]
    print(f"\nAll Gemini models in catalog ({len(geminis)}):")
    for m in geminis:
        print(f"  {m['id']} -> pricing: {m.get('pricing')}")

    # List free models
    frees = [m for m in models if ":free" in m["id"] or "free" in m["id"]]
    print(f"\nFree models ({len(frees)}):")
    for m in frees:
        print(f"  {m['id']} -> context: {m.get('context_length')}")

if __name__ == "__main__":
    main()
