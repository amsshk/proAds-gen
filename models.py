"""Shared dataclasses.

These live here rather than in workflows.py because activities.py needs to
annotate them too. Temporal converts an activity argument back into its
dataclass only when the parameter carries the type; without the
annotation it hands over a plain dict. workflows.py importing activities
and activities importing workflows would be a cycle, so both import this.
"""
from dataclasses import dataclass


@dataclass
class GenerateRequest:
    user_id: str
    prompt: str
    provider: str          # "kling" | "minimax" | "seedance" | "wan" | "cloudflare"
    seconds: int
    resolution: str
    aspect: str
    image_url: str | None = None
    # Sound on or off. Wan takes it as a real API setting; Kling 4.0 Flash
    # has none, so for Kling it only reaches the model through the
    # Director's prompt.
    audio: bool = True


@dataclass
class GenerateResult:
    asset_url: str
    credits_charged: int
    provider_job_id: str
