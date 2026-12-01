# Corpus 3: public multi-hop benchmark slice (HotpotQA)

50 questions from the HotpotQA dev set, distractor setting (`hotpotqa/hotpot_qa`, config
`distractor`, split `validation`), shuffled with seed 20261201 and filtered to level "hard",
non-yes/no answers, exactly two supporting paragraphs, plain-text titles, and an answer that
appears verbatim in a supporting paragraph.

- Paper: Yang et al., "HotpotQA: A Dataset for Diverse, Explainable Multi-hop Question
  Answering", EMNLP 2018. Site: https://hotpotqa.github.io/
- Dataset: https://huggingface.co/datasets/hotpotqa/hotpot_qa (fetched from its parquet export)
- Licence: **CC BY-SA 4.0** (https://creativecommons.org/licenses/by-sa/4.0/); the HotpotQA site
  states "HotpotQA is distributed under a CC BY-SA 4.0 License". The paragraphs are Wikipedia
  text, which is itself CC BY-SA. Redistribution is allowed with attribution and share-alike:
  the files in `documents/` and `answers.jsonl` stay under CC BY-SA 4.0 (the rest of the repo
  keeps its own licence).

## Why not MultiHop-RAG or GraphRAG-Bench

MultiHop-RAG (https://github.com/yixuantt/MultiHop-RAG, HF `yixuantt/MultiHopRAG`) is labelled
ODC-BY 1.0 for the dataset, but its corpus is third-party news articles whose own copyright the
label does not clearly cover, so redistributing article text is not clearly allowed.
GraphRAG-Bench has several unrelated variants and no single official dataset licence that is
clear for redistribution. The task brief says to fall back to HotpotQA when neither is clear.

## Layout

- `documents/`: 200 Markdown files, one per Wikipedia paragraph: for each question, its two
  supporting paragraphs plus two distractor paragraphs from the same question, de-duplicated
  by title. Each file is `# <Title>` then the paragraph, so its section label is the title.
- `answers.jsonl`: 50 rows in corpus 1's schema, all type `multihop` (HotpotQA has no
  unanswerable questions). `unit_label` is the paragraph title.
