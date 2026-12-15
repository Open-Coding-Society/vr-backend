# This code was generated using Claude (Anthropic).
"""First-try model: will a learner finish an OCS VR mission on the first attempt?

A binary classifier in PyTorch, built with the recipe from the "Introduction to Machine Learning" lesson:
data (tensors), a model (nn.Linear), a loss function (nn.BCEWithLogitsLoss), an optimizer (SGD) and a
training loop (predict, evaluate, adjust).

Inputs (both numbers):
    missions_done   missions the learner has already finished
    steps           steps in the mission they are about to start
Label:
    first_try       1 if they finished it on the first attempt, else 0

The data is datasets/first_try_practice.csv, which is MADE-UP practice data (scripts/make_first_try_data.py).
20% of the rows are hidden from training as the test set, and both accuracies are reported.

Responsible use: the inputs hold no names, emails or personal traits, and a low chance is only used to offer
extra help (hints before the mission), never to keep anyone out of a mission.
"""
import csv
import os
import random
import threading

import torch
from torch import nn

DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "datasets", "first_try_practice.csv")
INPUTS = ["missions_done", "steps"]
LABEL = "first_try"
TEST_SHARE = 0.2      # hide 20% of the rows from training
SEED = 0              # same split and same starting guess every run
EPOCHS = 1000
LEARNING_RATE = 0.5
THRESHOLD = 0.5       # a chance at or above this counts as "yes, first try"


def load_rows(path=DATA):
    """Every row of the CSV as (inputs, label), with the inputs as floats and the label as 0.0 or 1.0."""
    with open(path, newline="") as f:
        return [([float(row[name]) for name in INPUTS], float(row[LABEL])) for row in csv.DictReader(f)]


def split(rows, test_share=TEST_SHARE, seed=SEED):
    """Shuffle a copy of the rows, then hide the last test_share of them as the test set."""
    rows = list(rows)
    random.Random(seed).shuffle(rows)
    test_count = max(1, round(len(rows) * test_share))
    return rows[:-test_count], rows[-test_count:]


class FirstTryModel:
    def __init__(self, rows=None):
        rows = load_rows() if rows is None else rows
        train_rows, test_rows = split(rows)
        torch.manual_seed(SEED)

        # 1. Data: one row per finished mission. The inputs are scaled with the TRAINING rows' mean and
        #    spread only, so nothing about the test rows leaks into training.
        x_train = torch.tensor([inputs for inputs, _ in train_rows])
        y_train = torch.tensor([[label] for _, label in train_rows])
        self.mean = x_train.mean(dim=0)
        self.spread = x_train.std(dim=0).clamp(min=1e-6)
        x_train = self._scale(x_train)

        # 2. Model: 2 inputs, 1 output. 3. Loss function for yes/no labels. 4. Optimizer.
        self.model = nn.Linear(len(INPUTS), 1)
        loss_fn = nn.BCEWithLogitsLoss()
        optimizer = torch.optim.SGD(self.model.parameters(), lr=LEARNING_RATE)

        # 5. Training loop: predict, evaluate, adjust.
        for _ in range(EPOCHS):
            prediction = self.model(x_train)
            loss = loss_fn(prediction, y_train)
            optimizer.zero_grad()
            loss.backward()
            optimizer.step()
        self.final_loss = loss.item()

        self.train_rows = len(train_rows)
        self.test_rows = len(test_rows)
        self.train_accuracy = self._accuracy(train_rows)
        self.test_accuracy = self._accuracy(test_rows)

    def _scale(self, x):
        return (x - self.mean) / self.spread

    def _chances(self, inputs):
        with torch.no_grad():
            return torch.sigmoid(self.model(self._scale(torch.tensor(inputs, dtype=torch.float32))))

    def _accuracy(self, rows):
        chances = self._chances([inputs for inputs, _ in rows])
        guesses = (chances >= THRESHOLD).float().flatten().tolist()
        right = sum(1 for guess, (_, label) in zip(guesses, rows) if guess == label)
        return right / len(rows)

    def predict(self, missions_done, steps):
        """The chance (0 to 1) of a first try, and the yes/no decision at THRESHOLD."""
        chance = self._chances([[float(missions_done), float(steps)]]).item()
        return chance, chance >= THRESHOLD

    def stats(self):
        return {
            "inputs": INPUTS,
            "train_rows": self.train_rows,
            "test_rows": self.test_rows,
            "train_accuracy": round(self.train_accuracy, 3),
            "test_accuracy": round(self.test_accuracy, 3),
            "final_loss": round(self.final_loss, 4),
            "threshold": THRESHOLD,
            "practice_data": True,
        }


_model = None
_lock = threading.Lock()


def get_model():
    """The trained model, trained once on first use (it takes well under a second)."""
    global _model
    with _lock:
        if _model is None:
            _model = FirstTryModel()
        return _model
