# 历史版本来源 / Release provenance

[中文说明](../README.md) · [English guide](../README.en.md) · [Changelog](../CHANGELOG.md)

## 中文

2026-12-09 的后续许可变更只适用于携带新许可的主分支快照及后续发布。下列 10 个历史标签和原始安装包保持原有 MIT 及第三方授权；既有 MIT 权利不因主分支改用源码可用许可而撤回，详见 [授权说明](../COMMERCIAL_LICENSE.md)。

首次公开前，本地 Git 仓库没有开发提交，但保留了每个版本的 Debian 安装包、Python wheel 和 Debian changelog。本次将最近 10 个版本导入为独立提交、标签及 GitHub Release。

- 所有导入提交均在本次发布时创建，没有伪造早期提交日期或原开发历史。
- 每个版本的 Python 运行文件都与对应原 wheel 逐字节核对，原始安装包校验值也已核对。
- 0.34.4–0.36.0：运行源码来自 wheel；配置、服务文件、接入说明和 changelog 来自 Debian 包。pyproject.toml 根据 wheel 元数据重建。原始测试和完整 Debian 构建源文件缺失，不声称这是完整的原开发目录。
- 0.36.1–0.38.0：使用保留的工作区及归档补丁恢复开发目录，运行文件仍以原 wheel 逐字节核对。当前 main 保留完整测试和构建文件。
- 每个版本都附有原 `.deb`、原 `.whl`、校验值和双语更新说明。自动生成的 GitHub source archive 代表该标签的导入快照；以该版本的来源说明为准。
- 日期表中的日期是应用版本记录日期；GitHub 导入日期为 2026-12-09。主分支补充了公开使用文档与虚构账户示例图。

## English

The subsequent licensing change on 2026-12-09 applies to main-branch snapshots and later releases carrying the new license. The ten historical tags and original installers below retain their MIT and third-party licenses. Existing MIT rights are not withdrawn by the source-available license on main; see the [licensing guide](../COMMERCIAL_LICENSE.md#english).

Before the first public import, the local Git repository had no development commits. Debian packages, Python wheels, and Debian changelogs were retained. The ten most recent versions are now represented by separate import commits, tags, and GitHub Releases.

- Import commits are dated at publication time; earlier author dates and original development history were not fabricated.
- Runtime files for every version were checked byte for byte against its original wheel, and archived package checksums were verified.
- For 0.34.4–0.36.0, runtime source came from the wheel; configuration, service files, integration notes, and the changelog came from the Debian package. pyproject.toml was reconstructed from wheel metadata. Original tests and full Debian build sources were unavailable; these tags are not claimed as complete original development checkouts.
- For 0.36.1–0.38.0, the retained workspace and archived reverse diffs recovered the development tree. Runtime files were still verified against the original wheels. Current main includes the full test suite and build files.
- Each release includes the original `.deb`, original `.whl`, checksums, and bilingual notes. GitHub-generated source archives reflect the imported tag snapshot, subject to that version’s provenance description.
- Dates below are application version dates. The GitHub import date is 2026-12-09. Public user documentation and fictional-account UI examples were added on main.

| Version | Original date | Source evidence |
| --- | --- | --- |
| 0.34.4 | 2026-11-25 | 发布包恢复 / Package reconstruction |
| 0.35.0 | 2026-12-01 | 发布包恢复 / Package reconstruction |
| 0.35.1 | 2026-12-01 | 发布包恢复 / Package reconstruction |
| 0.35.2 | 2026-12-01 | 发布包恢复 / Package reconstruction |
| 0.36.0 | 2026-12-02 | 发布包恢复 / Package reconstruction |
| 0.36.1 | 2026-12-02 | 工作区及补丁恢复 / Workspace and reverse diffs |
| 0.36.2 | 2026-12-04 | 工作区及补丁恢复 / Workspace and reverse diffs |
| 0.36.3 | 2026-12-04 | 工作区及补丁恢复 / Workspace and reverse diffs |
| 0.37.0 | 2026-12-09 | 工作区及补丁恢复 / Workspace and reverse diffs |
| 0.38.0 | 2026-12-09 | 工作区及补丁恢复 / Workspace and reverse diffs |
