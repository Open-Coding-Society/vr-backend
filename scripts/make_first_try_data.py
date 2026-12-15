#!/usr/bin/env python3
# This code was generated using Claude (Anthropic).
"""Make datasets/first_try_practice.csv: MADE-UP practice data for the first-try model (model/first_try.py).

Each row is one finished OCS VR mission:
    missions_done   how many missions this learner had already finished (0 to 12)
    steps           how many steps the mission has (3 to 12), a stand-in for how hard it is
    first_try       1 if the learner finished it on the first attempt, else 0

The rows are generated, not real: more practice makes a first try more likely, and longer missions make it
less likely, with random noise on top. The seed makes the file the same every time. When the live server
has enough real training sessions, the same columns can be exported from the training_sessions table
(attempts == 1 is first_try) and this file replaced, with no code change.

Usage:  python scripts/make_first_try_data.py      (from the repo root)
"""
import csv
import math
import os
import random

ROWS = 160
SEED = 2026
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "datasets", "first_try_practice.csv")


def main():
    rng = random.Random(SEED)
    with open(OUT, "w", newline="") as f:
        out = csv.writer(f)
        out.writerow(["missions_done", "steps", "first_try"])
        for _ in range(ROWS):
            missions_done = rng.randint(0, 12)
            steps = rng.randint(3, 12)
            # The hidden rule the model has to find, plus noise.
            logit = 0.2 + 0.45 * missions_done - 0.38 * steps
            chance = 1 / (1 + math.exp(-logit))
            first_try = 1 if rng.random() < chance else 0
            out.writerow([missions_done, steps, first_try])
    print(f"wrote {ROWS} rows to {OUT}")


if __name__ == "__main__":
    main()
