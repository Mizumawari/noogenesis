"""Noogenesis P0: offline, dependency-free experiment harness.

Modules:
    events         typed events, deduplication, missing-data detection
    salience       deterministic scoring and leaky-integrator ignition
    policies       invocation policies A (periodic), B (event), C (salience)
    memory         memory store, retrieval modes, bounded expiring queue
    synthetic      seeded fixtures with pre-registered incident labels
    evaluate       preprocessing and scoring
    recombination  toy memory-recombination ablation
    experiments    command-line entry point

Status: experimental prototype. Nothing here calls a model.
"""

__version__ = "0.1.0"
