"""Cyclone cloud-mass segmentation: fine-tune DeepLabV3 (needs torch + torchvision).

Data layout (you create this from INSAT-3D/3DR IR imagery):
    data/processed/images/*.png   single-channel IR crops (cyclone-centred), any size
    data/processed/masks/*.png    binary masks (same filename), 255 = cyclone cloud
No masks yet? Bootstrap them with a brightness-temperature threshold
(cold cloud tops, e.g. BT < 235 K), then correct a few by hand, or label with GeoSAM2.

    python -m src.detect.segment --epochs 10
"""
import argparse
from pathlib import Path

import numpy as np
import torch
from PIL import Image
from torch.utils.data import DataLoader, Dataset
from torchvision.models.segmentation import deeplabv3_mobilenet_v3_large

SIZE = 256


class CycloneSeg(Dataset):
    def __init__(self, root="data/processed"):
        self.imgs = sorted(Path(root, "images").glob("*.png"))
        self.mask_dir = Path(root, "masks")

    def __len__(self):
        return len(self.imgs)

    def __getitem__(self, i):
        p = self.imgs[i]
        x = Image.open(p).convert("L").resize((SIZE, SIZE))
        y = Image.open(self.mask_dir / p.name).convert("L").resize((SIZE, SIZE), Image.NEAREST)
        x = torch.from_numpy(np.asarray(x, dtype=np.float32) / 255.0)[None].repeat(3, 1, 1)
        y = torch.from_numpy((np.asarray(y) > 127).astype(np.int64))
        return x, y


def train(epochs=10, bs=8, lr=1e-4, out="data/processed/deeplab_cyclone.pt"):
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    model = deeplabv3_mobilenet_v3_large(weights="DEFAULT", num_classes=21)
    model.classifier[4] = torch.nn.Conv2d(256, 2, 1)       # 2 classes: background / cyclone
    model.aux_classifier = None
    model.to(dev)
    dl = DataLoader(CycloneSeg(), batch_size=bs, shuffle=True)
    opt = torch.optim.AdamW(model.parameters(), lr=lr)
    for ep in range(epochs):
        model.train()
        tot = 0
        for x, y in dl:
            x, y = x.to(dev), y.to(dev)
            loss = torch.nn.functional.cross_entropy(model(x)["out"], y)
            opt.zero_grad(); loss.backward(); opt.step()
            tot += loss.item()
        print(f"epoch {ep + 1}/{epochs}  loss {tot / max(len(dl), 1):.4f}")
    torch.save(model.state_dict(), out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--epochs", type=int, default=10)
    train(ap.parse_args().epochs)
