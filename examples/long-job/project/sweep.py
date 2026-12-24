import json
import os
import time

os.makedirs("out", exist_ok=True)
best = None
for step in range(1, 13):
    time.sleep(1)  # stands in for real work
    score = -(step - 7) ** 2
    if best is None or score > best["score"]:
        best = {"step": step, "score": score}
    print(f"step {step}/12 score {score}", flush=True)
with open("out/best.json", "w") as f:
    json.dump(best, f)
    f.write("\n")
