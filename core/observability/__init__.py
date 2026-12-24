"""系统级指标聚合：跨项目统计节点完成率、KV 覆盖率、检索成功率等。

这一层的用途是「让引擎的表现可被观察」，而不是给单个用户看的。它扫描
projects/ 下所有项目的运行记录做聚合，因此结果反映的是整体趋势——某一次
运行失败了看不出来，一百次里有三十次在同一节点失败才会显现。

聚合放在这里、而不是塞进某个项目内部，是因为失败模式往往是**跨项目的**：
同一个节点的提示词有问题，会影响所有人。
"""

from core.observability.metrics import (
    SystemMetrics,
    SystemMetricsCollector,
    to_markdown_table,
)

__all__ = ["SystemMetrics", "SystemMetricsCollector", "to_markdown_table"]
