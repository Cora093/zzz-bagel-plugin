"""本局入仓前读取红色贵重物品名称，沿用贝果的识别和通知设置。

识别逻辑改编自 https://github.com/yakushi918/zzz-bagel-red ，许可见本目录 LICENSE。
"""

from .warehouse import inspect_warehouse

__all__ = ['inspect_warehouse']
