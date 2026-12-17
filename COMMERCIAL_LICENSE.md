# 使用范围与商业授权 / Usage and commercial licensing

[中文介绍](README.md) · [English guide](README.en.md) · [许可原文 / License](LICENSE)

## 中文

Vibe Monitor 采用 **Vibe Monitor Source-Available License 1.0**：个人及公司内部使用免费，转售或集成到收费产品需要另行购买商业授权。这是自定义的**源码可用许可**，不属于 OSI 定义的开源许可证；[LICENSE](LICENSE) 的英文原文是正式许可条款，本页为使用说明。

### 哪些用途免费

| 使用方式 | 新许可下的规则 |
| --- | --- |
| 个人学习、自用、研究或修改 | 免费 |
| 公司员工或为公司工作的承包人员内部使用 | 免费，包括营利性公司 |
| 用 Vibe Monitor 辅助开发收费软件或完成付费客户项目，但不将其代码或程序包含在交付产品中 | 免费 |
| 免费分享原版或修改版，且不构成收费产品的一部分 | 免费，须保留本许可和相关版权、第三方声明 |
| 出售、改名后出售或收费分发 Vibe Monitor 原版、修改版或受版权保护的部分 | 需要另行购买商业授权 |
| 将其代码或程序嵌入、集成或捆绑到收费产品，包括向客户提供相应功能的付费订阅或托管产品 | 需要另行购买商业授权 |

收费集成不以 Vibe Monitor 是否为主要功能或是否单独标价为条件。仅把它作为公司内部的开发、测试或运维工具，不属于收费集成。使用它辅助完成的独立作品、代码和任务输出，不会因此受到本许可约束；不要求公开内部修改。

### 如何取得商业授权

通过 [GitHub Issues](https://github.com/z429565955/vibe-monitor/issues/new) 联系维护者 [z429565955](https://github.com/z429565955)，注明“商业授权咨询”，简述产品用途以及计划转售、集成或分发的方式。公开询价不需要提供合同、付款信息或其他机密资料。

费用按用途另行协商，本项目没有公布统一价格。实际授权由双方另行书面确认，至少明确：授权双方、软件版本或代码范围、允许的销售或集成方式、分发范围、期限、费用和付款条件。商业使用须在获得授权并满足约定付款条件后开始。提出询价、捐赠或未经约定的付款本身不构成授权；本页也不是一份已经生效的商业合同。

商业许可仅涵盖授权方有权许可的部分，不替代第三方许可，也不会自动取得其他贡献者的商业再授权权。此自定义文本未经过独立律师审阅；签署具体商业协议前，应结合实际交易核对条款。

### 历史 MIT 版本与第三方组件

本许可于 **2026-12-09** 引入，适用于携带该许可的主分支快照及后续发布。变更前的主分支提交为 [`7833667`](https://github.com/z429565955/vibe-monitor/tree/7833667f586613f3002bfa0c0e00d9766cd1bb43)。

**已发布的 `v0.34.4`–`v0.38.0` 标签、安装包和变更前的主分支历史继续按其原许可提供。**原已按 MIT 授权的代码仍可依 MIT 使用、修改、分发和商用，即使同样的代码保留在新快照中也不例外。原始许可见 [历史 MIT 文本](docs/legacy-mit-license.txt)。更换本文件、删除旧下载或给相同代码改版本号，都不能收回已有的 MIT 授权。

许可调整当时只涉及源码仓库、说明与打包元数据。后续 **0.39.0** 安装包携带当前源码可用许可；已归档 **0.38.0** 的原有 MIT 授权不变。

内置 Lark Channel SDK 保持 [MIT 许可](vendor/lark-channel-sdk/LICENSE)，其中 Protocol Buffers 保持 [BSD-3-Clause 许可及声明](vendor/lark-channel-sdk/THIRD_PARTY_NOTICES.md)。其他独立依赖也保留各自许可。新条款不覆盖这些独立授权。

## English

Vibe Monitor uses the **Vibe Monitor Source-Available License 1.0**: personal and internal business use are free; resale and inclusion in paid products require a separately purchased commercial license. This is a custom **source-available** license, not an OSI-defined open-source license. The English text in [LICENSE](LICENSE) governs; this page explains its use.

### Free use and commercial licensing

| Use | Rule under the new license |
| --- | --- |
| Personal use, study, research, or modification | Free |
| Internal use by employees or contractors acting for an organization | Free, including for-profit businesses |
| Using Vibe Monitor to help develop a paid product or perform paid client work, without including its code or program in the delivered product | Free |
| Sharing original or modified copies free of charge, outside a paid product | Free; retain this license and applicable copyright and third-party notices |
| Selling, rebranding and selling, or distributing for a fee the original software, a modified version, or copyright-protected portions | Separate paid commercial license required |
| Embedding, integrating, or bundling its code or program into a paid product, including a paid subscription or hosted product that provides the relevant functionality to customers | Separate paid commercial license required |

Paid integration does not depend on whether Vibe Monitor supplies the main feature or has an itemized price. Merely using it internally for development, testing, or operations is not paid integration. Independent work, code, and task outputs do not fall under this license merely because Vibe Monitor helped you create them. Private modifications need not be published.

### Obtaining a commercial license

Contact maintainer [z429565955](https://github.com/z429565955) through [GitHub Issues](https://github.com/z429565955/vibe-monitor/issues/new), using “Commercial license inquiry” and a short description of the intended product and resale, integration, or distribution. Do not include confidential contracts or payment details in a public inquiry.

Fees are negotiated for the intended use; no standard price is published. The parties must separately agree in writing on the licensor and licensee, covered versions or code, permitted sales or integration, distribution scope, duration, fees, and payment conditions. Commercial use may begin only after authorization is obtained and its payment conditions are met. An inquiry, donation, or unsolicited payment is not authorization. This page is not an executed commercial contract.

A commercial license covers only rights the licensor is authorized to grant. It does not replace third-party licenses or automatically obtain commercial relicensing rights from other contributors. This custom text has not received independent legal review; review the terms for the actual transaction before executing a commercial agreement.

### Earlier MIT versions and third-party components

This license was introduced on **2026-12-09** for main-branch snapshots and later releases carrying it. The preceding main-branch commit is [`7833667`](https://github.com/z429565955/vibe-monitor/tree/7833667f586613f3002bfa0c0e00d9766cd1bb43).

**The published `v0.34.4`–`v0.38.0` tags, installers, and earlier main-branch history retain their original licenses.** Code already licensed under MIT can still be used, modified, distributed, and used commercially under MIT, even where the same code is retained in a later snapshot. See the [original MIT text](docs/legacy-mit-license.txt). Replacing a license file, removing old downloads, or renumbering unchanged code does not revoke those rights.

The initial licensing change affected repository licensing, documentation and packaging metadata only. The subsequent **0.39.0** package carries the current source-available license; archived **0.38.0** retains its original MIT license.

The bundled Lark Channel SDK retains its [MIT license](vendor/lark-channel-sdk/LICENSE); its Protocol Buffers runtime retains its [BSD-3-Clause license and notices](vendor/lark-channel-sdk/THIRD_PARTY_NOTICES.md). Other independent dependencies retain their own licenses. This license does not override those separate grants.
