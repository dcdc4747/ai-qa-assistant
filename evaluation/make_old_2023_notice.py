"""合成一份 2023 年旧版迎新通知（与 2024 真实材料在「新生服务系统开放时间」上口径不同），用于版本冲突测试。"""
from docx import Document
from pathlib import Path
OUT = Path(__file__).resolve().parent / "customer_samples"
doc = Document()
doc.add_heading("某职业学院 2023 年新生服务系统开通通知（旧版，合成测试样例）", level=1)
doc.add_paragraph("某职业学院2023年新生服务访问地址：http://example.edu.cn/")
doc.add_paragraph("2023年新生服务系统开放时间：2024-06-15 08:30 至 2024-08-20 18:00。")
doc.add_paragraph("请 2023 级新生在开放时间内完成信息采集。")
doc.save(str(OUT / "某职业学院2023年新生服务系统开通通知（旧版合成样例）.docx"))
print("saved")
