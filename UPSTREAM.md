# Upstream provenance

- **Main project:** [AFK-surf/xnulinux](https://github.com/AFK-surf/xnulinux). The normalized base tree matches [upstream commit 88decfe85160f39afa5c5f612212808c865b4c05](https://github.com/AFK-surf/xnulinux/commit/88decfe85160f39afa5c5f612212808c865b4c05) byte for byte.
- **Android kernel reference in the original port notes:** [AOSP kernel/common at 9957fce3cd68bfbf272e7032cf36bb4668c7a9e2](https://android.googlesource.com/kernel/common/+/9957fce3cd68bfbf272e7032cf36bb4668c7a9e2/).
- **Piano kernel reference in those notes:** [MiCode/Xiaomi_Kernel_OpenSource at 45fb9bd6ae5ba2942fc1d53e4b6b46ef76992f71](https://github.com/MiCode/Xiaomi_Kernel_OpenSource/commit/45fb9bd6ae5ba2942fc1d53e4b6b46ef76992f71). See [docs/android.md](docs/android.md) for scope.
- **XNU:** [Apple's open-source XNU repository](https://github.com/apple-oss-distributions/xnu). This snapshot includes the original XNU patch set, not an Apple installation image. See the original README and retained licenses.
- **Local snapshot:** the original base source archive plus the original piano overlay (overlay wins where paths coincide). The original sources remain unchanged. The separate [bring-up note](PIANO-BRINGUP.md) documents what was and was not tested on the tablet.
