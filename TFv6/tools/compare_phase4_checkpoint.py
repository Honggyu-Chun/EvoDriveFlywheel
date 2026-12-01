"""Compare the official and fine-tuned checkpoints on identical PC observations."""

import argparse
import json
import os
from pathlib import Path
from unittest.mock import patch

import numpy as np
import timm
import torch
import yaml
from lead.config import load_lead_config
from lead.evaluation.inference.policy_runner import PolicyRunner

from verify_baseline import (
    DATA,
    DEVICE,
    OBSERVATION,
    load_runner,
    outputs,
    postprocess,
    scene_loader,
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkpoint", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if Path(os.environ.get("PY123D_DATA_ROOT", "")).resolve() != DATA:
        parser.error("Set PY123D_DATA_ROOT to the existing Phase 2 public example")
    torch.set_num_threads(1)
    torch.backends.cuda.matmul.allow_tf32 = True
    torch.backends.cudnn.allow_tf32 = True
    initial, _ = load_runner()
    config = load_lead_config(
        yaml.safe_load((args.checkpoint / "config.yaml").read_text()),
        raise_on_unknown_key=False,
    )
    assert config.evaluation.inference.strict_weight_load
    create_model = timm.create_model

    def constructor(name, *rest, **kwargs):
        if kwargs.get("pretrained"):
            assert name == "resnet34"
            kwargs["pretrained"] = False
        return create_model(name, *rest, **kwargs)

    with patch.object(timm, "create_model", side_effect=constructor):
        fine_tuned = PolicyRunner(config, str(args.checkpoint.resolve()), DEVICE)
    loader = scene_loader(initial.lead_config)
    maxima = {}
    examples = []
    for anchor in (40, 41, 42, 45, 50, 55, 58, 59):
        scene = loader.read(anchor, False, OBSERVATION)
        batch = initial.policy.features_to_batch(
            initial.policy.build_features(scene), DEVICE
        )
        base, new = initial.forward(batch), fine_tuned.forward(batch)
        base_fields, new_fields = outputs(base), outputs(new)
        for key, value in base_fields.items():
            delta = (value.float() - new_fields[key].float()).abs().max().item()
            maxima[key] = max(maxima.get(key, 0.0), float(delta))
        before = postprocess(base, initial.lead_config)
        after = postprocess(new, config)
        examples.append(
            {
                "anchor": anchor,
                "before": before,
                "after": after,
                "route_max_m": float(
                    np.linalg.norm(
                        np.subtract(before["route"], after["route"]), axis=-1
                    ).max()
                ),
                "waypoint_max_m": float(
                    np.linalg.norm(
                        np.subtract(
                            before["future_waypoints"], after["future_waypoints"]
                        ),
                        axis=-1,
                    ).max()
                ),
                "semantic_class_change_fraction": float(
                    (base.semantic.argmax(1) != new.semantic.argmax(1))
                    .float()
                    .mean()
                    .item()
                ),
                "bev_class_change_fraction": float(
                    (base.bev_semantic.argmax(1) != new.bev_semantic.argmax(1))
                    .float()
                    .mean()
                    .item()
                ),
            }
        )
    args.output.write_text(
        json.dumps(
            {"max_abs_output_delta": maxima, "examples": examples},
            indent=2,
            allow_nan=False,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
