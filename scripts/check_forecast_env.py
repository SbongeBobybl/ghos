from __future__ import annotations

import sys
import warnings

warnings.filterwarnings("ignore", message="Failed to initialize NumPy.*")

try:
    import torch
    import torchgen  # noqa: F401 - torch imports this at runtime
    from torch import nn

    model = nn.LSTM(input_size=5, hidden_size=8, num_layers=2, batch_first=True)
    x = torch.zeros((1, 4, 5), dtype=torch.float32)
    with torch.no_grad():
        y, _ = model(x)
    if tuple(y.shape) != (1, 4, 8):
        raise RuntimeError(f"unexpected LSTM output shape: {tuple(y.shape)}")
    print(f"[LSTM] Python {sys.version.split()[0]} torch {torch.__version__} torchgen OK LSTM forward OK")
except Exception as exc:
    print(f"[LSTM] BROKEN: {type(exc).__name__}: {exc}", file=sys.stderr)
    raise
