# GeoLabel Studio · 地景智标

A local GeoTIFF annotation tool for land-cover segmentation. Draw masks, compare two annotations on the same grid and export georeferenced training data. The interface is in Chinese.

地景智标把**原图、掩膜和矢量标注放在同一像元网格**上。可以只标一个窗口，也可以按网格连续处理整景影像。手工标注不需要账号、显卡或在线模型。

## 第一次标注

使用 Python 3.12。在项目根目录打开 PowerShell，创建独立环境并生成一张虚构的练习图。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe examples/make_demo.py
.\.venv\Scripts\python.exe server.py --open
```

macOS 或 Linux 可用 `python3.12 -m venv .venv`，将后续命令中的 Python 路径换成 `.venv/bin/python`。也可以用 `python server.py --port 8768` 指定端口，再访问 <http://127.0.0.1:8768/>。

1. 输入标注员代号，点击「导入影像」，选择 `examples/practice.tif`，勾选「仅用于练习，不进入训练」。示例中的河流、道路、树林和屋顶由程序生成，坐标仅用于演示。
2. 选择水体，沿河岸点击绘制多边形，按 Enter 闭合。按住 R 查看原图，按 M 查看纯色标签。画笔可补齐细小区域。
3. 按 Ctrl+S 保存。打开「导出数据」，先导出草稿检查边界。完整包要求有效区域已判读、疑点已处理，练习包始终按练习数据对待。

## 从影像到训练样本

| 步骤 | 需要留意的细节 |
| --- | --- |
| 导入 | 输入须为内嵌坐标系、北向上、无旋转的 GeoTIFF。单次上传上限为 1 GiB，单窗口边长上限为 2048 像素。整景可按网格切片。 |
| 标注 | 波段组合和拉伸仅影响显示。按 L 定位，按 1–6 选择类别，按 I 将像元标为忽略。未标像元保留独立编码。 |
| 复核 | 两个代号可对同一图块分别保存。覆盖完整后可比较分歧。代号用来区分草稿，不提供用户权限隔离。 |
| 导出 | 完整包包含原始图块、单波段掩膜、类别 PNG、GeoPackage 和质检记录。需要时可同时导出 Shapefile。跨格导出保留分块边界。 |
| 读取 | 通过 `training_reader.inspect_bundle(path)` 查看包，`training_reader.load_tile(path)` 读取正式训练样本。练习数据不会作为正式训练样本返回。 |

类别按 0–5 依次为水体、林木、草地、人工地表、耕地和裸地。254 表示未标，255 表示忽略。**0 是水体**，训练时应按任务设置 `ignore_index=255`。

## 数据和可选模型

- 服务只监听本机回环地址。`data/` 保存导入的影像与工作记录，`exports/` 保存导出包，`work/` 用于临时处理。迁移前应停服备份。导出文件可能包含原始影像、坐标、文件名、标注员代号和备注。
- 登记过的练习影像可在同一工作区中辅助识别。重采样、重新处理或更换工作区后，请重新确认练习标记。
- **点选分割**可选。使用 `python -m pip install -r requirements-sam.txt` 安装额外依赖。按[上游模型说明](https://huggingface.co/Xenova/slimsam-77-uniform/tree/5850ab45f587c112167512ffef949107115e26a0/onnx)取得 `vision_encoder_quantized.onnx` 和 `prompt_encoder_mask_decoder_quantized.onnx`，放到项目根目录的 `models/` 后重启。`assistant_model.py` 会校验文件摘要。仓库不含权重。
- **整图预标注**可选。在「模型中心」填入你实际有权使用的视觉模型 ID。连接测试会发送合成色块。确认调用预标注时会发送两张图块预览和指令，包括补充文字。云端服务可能计费。使用本机兼容服务时也请核对其转发设置。模型候选需人工复核。
- 软件不附带真实遥感数据。导入、分享或发送影像前，请确认相应使用权限。

## 测试

激活虚拟环境后运行以下命令。测试使用合成栅格和临时工作区，不需要模型权重或云端密钥。

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q tests
```

测试覆盖空白启动、影像裁切、坐标定位、双标比对、练习标记、批量导出及训练包读回。真实模型调用与特定设备上的 GIS 软件兼容性需要单独验证。

## 许可

本项目代码按 [MIT](LICENSE) 许可发布。图标保留 [Lucide 和 Feather 的许可声明](static/LICENSE-lucide.txt)。第三方软件、模型和用户自行导入的数据各自适用原有条款。
