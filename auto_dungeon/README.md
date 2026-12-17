# auto_dungeon — 明日之后副本自动锁敌开火/寻路

- scripts/: mrzh_auto_aim.py（内核内存读取 + 自动锁敌/开火/寻路）、面包屑记录与可视化
- launchers/: Windows 启动脚本（需配合 MuMu 模拟器 + 内核模块 paradise_x86.ko / pclient / minitouch）
- data/: 面包屑路线数据（mrzh_breadcrumbs_dense.json: 密集可走点）
- docs/: 阶段/模型指纹/Boss/标定等文档
- tools/: 内核扫描/场景/遮挡探测小工具

说明：内存读取全部走内核模块 + /data/local/tmp/pclient。
