# 私のクロードの利用枠をいちばん食っていたのは別のAIでした

一週間分の使用量が、ほんの1時間ほどで約60%から67%に。私がその間に何をしたか、いくら思い返しても分からないわけです。

この記事に合わせて用意したものです。記事:https://ai-sns-site.pages.dev/a/ai-wrapper-usage-limits

## 試す

Claude Code か Codex に、こう頼んでください。

> https://github.com/MGC-inc/article-ai-wrapper-usage-limits を読んで、何ができるか説明してから、例を動かして見せて。

## 入っているもの

| どこ | 何 |
|---|---|
| [`claude-gate/`](claude-gate/) | Claudeへの頼みすぎを止める改札 |
| [`data/weekly-usage.csv`](data/weekly-usage.csv) | Claudeの一週間分の枠、15分で69%から72%に |
| [`sources.md`](sources.md) | 記事に出てきた事実の出典 |

ふだん使っているCLIの一式は [one-chat-kit](https://github.com/MGC-inc/one-chat-kit) にあります。MITライセンス。使ってみて分かったことがあれば、Issues に書いてもらえるとうれしいです。
