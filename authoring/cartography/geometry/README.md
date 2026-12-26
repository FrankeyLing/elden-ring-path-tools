# 从史东薇尔城到宁姆格福

[制作命令](../../README.md)会把城内路线分配给史东薇尔城分包。离开城门、跨入另一处分包的边会进入桥接文件，玩家程序就可以把城门两侧的路线连接起来。

`calibration.py` 提供地图定位与显示位置共用的拟合计算。`display.py` 会根据确定的端点画出路线，如果定位缺失就记录缺口。请在 `data/v1/entities/route-display-geometry-v1.json` 查阅具体的路线状态，再按 `data/v1/packages/manifest.json` 中的来源摘要核对路网。
