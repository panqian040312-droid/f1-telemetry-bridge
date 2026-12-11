# -*- coding: utf-8 -*-
"""兼容入口。**口径与实现全部收在 `ers.py`**，这里只做转发，不再重复解析。

    python verify_ers.py --raw raw/xxx.bin            # 等价于 python ers.py --raw ...
    python verify_ers.py --raw raw/xxx.bin --csv out.csv
    python verify_ers.py --check                      # 结构体/偏移自检

为什么保留这个名字：交接单和索引里写的是它，历史上也一直这么敲。
改口径请改 `ers.py`，别在这个文件里加逻辑 —— 两个地方各写一份，下次又会跑偏。
"""
from ers import main

if __name__ == "__main__":
    raise SystemExit(main())
