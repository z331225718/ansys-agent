"""人工登记测试用的合成曲线，不读取工程或真实求解结果。"""
import base64


def inputs():
    # 两种测试配置的分界和截止点均使用文件中的原始样点。
    lines = ["# GHz S RI R 50"]
    for freq in (0, 10, 20, 28, 29, 33, 35, 38, 40, 48, 56, 67):
        near, far, through = 0.10 + freq / 1000, 0.08 + freq / 1000, 0.84 - freq / 400
        lines.extend([
            f"{freq} {near:g} 0  0 0  {through:g} 0  0 0",
            f"0 0  {near:g} 0  0 0  {through:g} 0",
            f"{through:g} 0  0 0  {far:g} 0  0 0",
            f"0 0  {through:g} 0  0 0  {far:g} 0",
        ])
    tdr = "Time [ps],TDRZ(Diff1) [ohm]\n0,90\n10,89\n20,84\n40,94\n60,88\n80,89\n100,90\n"
    return dict(ports=[1, 2, 3, 4],
                s4p=base64.b64encode(("\n".join(lines) + "\n").encode("ascii")).decode("ascii"),
                tdr=base64.b64encode(tdr.encode("ascii")).decode("ascii"))
