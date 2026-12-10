"""High-accuracy Indian ANPR engine (ONNX detector + RapidOCR + number lock)."""

from .pipeline import ANPRPipeline, EngineConfig, FrameResult

__all__ = ["ANPRPipeline", "EngineConfig", "FrameResult"]
