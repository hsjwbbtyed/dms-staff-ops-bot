"""DMS 适配器接口。

整个「壳」的核心设计：界面、机器人、脚本都只依赖这个接口，不直接碰 DMS。
今天适配器后面是 DMS（脚本/接口），将来可以换成自有系统，上层不用改。
"""
from abc import ABC, abstractmethod
from typing import Dict, List, Optional

from ..models import Task


class DmsAdapter(ABC):
    name = "base"

    # ---- 读 ----
    @abstractmethod
    def list_tasks(self, station: Optional[str] = None, status: Optional[str] = None,
                   dispatcher: Optional[str] = None, keyword: Optional[str] = None) -> List[Task]: ...

    @abstractmethod
    def get_task(self, code: str) -> Optional[Task]: ...

    @abstractmethod
    def list_dispatchers(self, station: Optional[str] = None) -> List[str]: ...

    @abstractmethod
    def list_couriers(self, station: Optional[str] = None) -> List[str]: ...

    # ---- 写 ----
    @abstractmethod
    def update_task(self, code: str, new_dispatcher: str, pre_courier: Optional[str]) -> Task: ...

    @abstractmethod
    def run_action(self, action: str, codes: List[str]) -> Dict[str, str]:
        """action: confirm / push / revoke / merge / split / route_plan。
        返回 {code: 结果说明}，失败的单也写进结果，不抛整体异常。"""

    # ---- 问题件工作台 ----
    @abstractmethod
    def list_problems(self, waybill_nos: Optional[List[str]] = None, status_name: Optional[str] = None):
        """返回 List[ProblemItem]"""

    @abstractmethod
    def list_close_reasons(self) -> List[dict]:
        """关单原因字典（两级）：[{code,label,children:[{code,label}]}]"""

    @abstractmethod
    def close_problems(self, ids: List[int], reason: str, sub_reason: Optional[str], remark: str) -> Dict[str, str]:
        """关单。返回 {问题件ID: 结果说明}"""
