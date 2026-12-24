# 模型回答前的原文核对底稿

页码为 PDF 从 1 开始计数，Polisis 第 1 页为封面。该底稿独立保存，模型输入仅使用产品正常选出的片段。

|核对点| Wilson PDF | Polisis PDF | 判断 |
|---|---|---|---|
|共同点|第 4 页 “selects a practice category”|第 5 页 “leverage the Online Privacy Policies (OPP-115) dataset”|后者直接复用前者的标注数据，类别和细粒度属性是可对照的表示层。|
|方法差异|第 4 页 “specifies values and text spans”|第 5 页 “a hierarchy of classifiers”|前者由人工为文本标类别、属性值及原文范围，后者训练模型预测标签。|
|评价边界|第 6 页 “limitations on annotator agreement”|第 6 页 “50 policies as a testing set” 和 “F1 scores”|前者分析人工标注的相符程度与归并，后者对保留测试集报告预测评价。测量对象不同，分数无法直接排名。|
