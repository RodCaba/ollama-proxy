"""Samples CPU, RAM and (NVIDIA) GPU usage while a request is in flight."""

import asyncio

import psutil

try:
    import pynvml

    pynvml.nvmlInit()
    _gpu_handle = pynvml.nvmlDeviceGetHandleByIndex(0)
    GPU_AVAILABLE = True
except Exception:
    _gpu_handle = None
    GPU_AVAILABLE = False

SAMPLE_INTERVAL_S = 0.5

# psutil's first cpu_percent() call returns a meaningless value; prime it once
# at import so even sub-interval requests get a real reading.
psutil.cpu_percent(interval=None)


class ResourceSampler:
    def __init__(self) -> None:
        self.cpu: list[float] = []
        self.ram: list[float] = []
        self.gpu: list[float] = []
        self.vram: list[float] = []
        self._task: asyncio.Task | None = None

    def _sample(self) -> None:
        self.cpu.append(psutil.cpu_percent(interval=None))
        self.ram.append(psutil.virtual_memory().used / (1024**2))
        if _gpu_handle is not None:
            try:
                util = pynvml.nvmlDeviceGetUtilizationRates(_gpu_handle)
                mem = pynvml.nvmlDeviceGetMemoryInfo(_gpu_handle)
                self.gpu.append(float(util.gpu))
                self.vram.append(mem.used / (1024**2))
            except pynvml.NVMLError:
                pass

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(SAMPLE_INTERVAL_S)
            self._sample()

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> dict:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        if not self.cpu:  # request finished before the first tick
            self._sample()

        def agg(xs: list[float]) -> tuple[float | None, float | None]:
            if not xs:
                return None, None
            return round(sum(xs) / len(xs), 1), round(max(xs), 1)

        cpu_avg, cpu_peak = agg(self.cpu)
        ram_avg, ram_peak = agg(self.ram)
        gpu_avg, gpu_peak = agg(self.gpu)
        vram_avg, vram_peak = agg(self.vram)
        return {
            "cpu_avg": cpu_avg, "cpu_peak": cpu_peak,
            "ram_avg_mb": ram_avg, "ram_peak_mb": ram_peak,
            "gpu_avg": gpu_avg, "gpu_peak": gpu_peak,
            "vram_avg_mb": vram_avg, "vram_peak_mb": vram_peak,
        }
