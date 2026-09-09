-- 0014 declared 1536 dimensions but only pgai's column type honoured it: the
-- litellm call went out without an output-dimensionality request, so Gemini
-- returned its native 3072 and the worker died on every document with
-- "expected 1536 dimensions, not 3072" — the real cause of the never-draining
-- vectorizer backlog (issue #172), which had been read as empty Gemini prepay
-- billing. extra_options is forwarded to litellm.embedding() as kwargs.
update ai.vectorizer
set config = jsonb_set(
  config,
  '{embedding}',
  ai.embedding_litellm(
    'gemini/gemini-embedding-001',
    1536,
    api_key_name => 'GEMINI_API_KEY',
    extra_options => '{"dimensions": 1536}'::jsonb
  )
)
where name = 'document_chunks';

-- Chunks embedded before this fix cannot exist (the worker never wrote one),
-- so there is nothing to re-queue.
