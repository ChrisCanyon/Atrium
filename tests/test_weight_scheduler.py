"""Budget, identity and capability gates for the static scheduler prototype."""

import unittest

from control import weight_scheduler


def manifest():
    tensors = [{"name": "token_embd.weight", "bytes": 10, "offset": 0}]
    offset = 10
    for layer in range(2):
        for role in ("gate", "up", "down"):
            tensors.append({"name": f"blk.{layer}.ffn_{role}_exps.weight", "bytes": 10, "offset": offset})
            offset += 10
    return {"version": 1, "model_id": "test", "files": [{"path": "models/test.gguf", "sha256": "a"*64, "bytes": offset, "tensors": tensors}]}


class SchedulerTests(unittest.TestCase):
    def tiers(self):
        return [{"id": "hot", "node": "primary", "kind": "vram", "capacity_bytes": 40, "runtime_device": "CUDA0"},
                {"id": "cold", "node": "secondary", "kind": "ram", "capacity_bytes": 30, "runtime_device": "RPC1[127.0.0.1:50062]"}]

    def test_hot_expert_banks_stay_together_and_within_budgets(self):
        plan = weight_scheduler.make_plan(manifest(), {"tiers": self.tiers(), "access_counts": {"blk.1.expert_banks": 100}}, {"primary", "secondary"})
        placements = {row["id"]: row for row in plan["assignments"]}
        self.assertEqual(placements["blk.1.expert_banks"]["tier"], "hot")
        self.assertEqual(len(placements["blk.1.expert_banks"]["tensors"]), 3)
        self.assertEqual(plan["usage_bytes"], {"hot": 40, "cold": 30})
        self.assertFalse(plan["supports_live_migration"])
        self.assertTrue(plan["placement_change_requires_reload"])

    def test_requires_verified_replica_on_every_target(self):
        with self.assertRaisesRegex(ValueError, "verified"):
            weight_scheduler.make_plan(manifest(), {"tiers": self.tiers()}, {"primary"})

    def test_impossible_pinned_placement_fails_instead_of_overcommitting(self):
        tiers = self.tiers()
        tiers[1]["capacity_bytes"] = 20
        with self.assertRaisesRegex(ValueError, "capacity"):
            weight_scheduler.make_plan(manifest(), {"tiers": tiers, "pinned_placement": {"blk.0.expert_banks": "cold"}}, {"primary", "secondary"})

    def test_placement_change_is_local_preparation_and_requires_reload(self):
        specification = {"tiers": self.tiers(), "access_counts": {"blk.1.expert_banks": 100},
                         "previous_placement": {"blk.1.expert_banks": "cold"}}
        plan = weight_scheduler.make_plan(manifest(), specification, {"primary", "secondary"})
        self.assertEqual(plan["relocations"][0]["source"], "target-node-local-replica")
        options = weight_scheduler.runtime_options(plan)
        self.assertTrue(options["placement_change_requires_reload"])
        plan["supports_live_migration"] = True
        with self.assertRaises(ValueError):
            weight_scheduler.runtime_options(plan)


if __name__ == "__main__":
    unittest.main()
