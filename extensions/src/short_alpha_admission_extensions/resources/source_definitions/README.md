# 数据源定义

这里保存数据源的声明性资源：source id、版本、支持的数据集、字段映射、PIT 发布时间假设和刷新能力。

具体 Python adapter 放在 `src/short_alpha_admission_extensions/data_sources/`；这里的文件只描述数据源，不实现抓取逻辑。新增供应商时应同时提交一个 source definition 和对应的 adapter 测试。
