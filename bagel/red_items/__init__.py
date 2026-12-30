"""本局入仓前读取红色贵重物品名称，沿用贝果的识别和通知设置。

读名逻辑由独立插件 zzz-bagel-red 的作者移植。
"""

from .warehouse import inspect_warehouse

__all__ = ['inspect_warehouse']
