# aec3.exe 从哪来的

## 这是什么

WebRTC 的 AEC3 回声消除，从 `shapedbyiris/AEC3`（`ewan-xu/AEC3` 的 fork，多了 CMake 构建）编译而来。

命令行：

```
aec3.exe 参考.wav 麦克风.wav 输出.wav
```

三路都是 16 bit 单声道 PCM。参考 = 系统正在放什么（WASAPI 回环），麦克风 = 麦克风收到什么。
内部自带延迟估计，**不需要事先对齐**。

## 为什么不用 MSVC

MSVC 是官方支持路线，但要装 VS Build Tools（C 盘 1.5–2.5 GB，E 盘 3 GB）。
这里改用便携版 MinGW 把源码整体重编，编译器自洽，**C 盘零占用**。
代价是 WebRTC 里有几处 MSVC 独占写法要打补丁，见下。

## 版本

| 组件 | 版本 | 占用 |
|---|---|---|
| w64devkit（GCC） | 2.10.1，g++ 16.2.0 | 解压 727 MB |
| shapedbyiris/AEC3 源码 | master | zip 6.3 MB |
| CMake | 4.4.4（pip 装） | — |
| 产物 aec3.exe | — | 17.8 MB，静态链接，不依赖 DLL |

## 复现步骤

```bash
# 1. 编译器（绿色，解压即用）
curl -L -o w64devkit.7z.exe https://github.com/skeeto/w64devkit/releases/download/v2.10.1/w64devkit-x64-2.10.1.7z.exe
./w64devkit.7z.exe -y -ow64devkit

# 2. 源码
curl -L -o aec3s.zip https://github.com/shapedbyiris/AEC3/archive/refs/heads/master.zip
python -c "import zipfile;zipfile.ZipFile('aec3s.zip').extractall('aec3s-src')"

# 3. 打下面两处补丁

# 4. 构建。必须用 RelWithDebInfo：Release 会开 LTO，
#    而 w64devkit 没带 linker plugin，报 "LTO support has not been enabled in this configuration"
export PATH="<w64devkit>/bin:$PATH"
cd aec3s-src/AEC3-master
cmake -G "MinGW Makefiles" -DCMAKE_BUILD_TYPE=RelWithDebInfo -B build-rel -S .
cmake --build build-rel -j 8

# 5. CMake 生成的链接顺序解不开循环依赖，最后一步手动链
cd build-rel
c++ -O2 CMakeFiles/demo.dir/objects.a -o demo.exe \
    -Wl,--start-group libAEC3.a libapi.a libbase.a -Wl,--end-group -lwinmm
```

## 打的两处补丁

### 1. `audio_processing/aec3/clockdrift_detector.h`

加一行 `#include <cstddef>`。

原文件漏了这行，`size_t` 未定义 → 成员 `stability_counter_` 的声明整段失效 →
报一串"未声明"的连锁错误（看起来像别的问题，实际根因只有这一个）。

### 2. `base/rtc_base/platform_thread_types.cc`

`__try / __except` 是 MSVC 独占的结构化异常语法，GCC 不认。
这段的全部作用是让调试器里线程显示名字，跟音频处理没有任何关系，去掉保护直接调用即可。

## 已知限制

- **只能离线处理 wav**。demo 是一次读完整个文件，要实时得改成流式。
- 会往 stderr 刷几百帧进度条，程序化调用必须屏蔽（`aec_probe.py` 里已经屏蔽）。
- 按输入采样率走。实测 16 kHz 单声道 16 bit 正常。

## 清理

只保留 `vendor/aec3/aec3.exe`（17.8 MB）就能跑。以下都可以删：

| 路径 | 占用 | 是什么 |
|---|---|---|
| `vendor/w64devkit/` | 727 MB | 编译器 |
| `vendor/aec3s-src/` | 约 400 MB | 源码 + 构建目录 |
| `vendor/*.zip`、`vendor/w64devkit.7z.exe` | 约 75 MB | 下载件 |

要重新编的话按上面步骤再来一遍，二十来分钟。
