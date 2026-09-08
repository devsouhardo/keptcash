-- Embeddings move from OpenAI (text-embedding-3-small) to Gemini
-- (gemini-embedding-001 via pgai's litellm implementation), so the whole AI
-- surface runs on one Google key: the vectorizer worker reads GEMINI_API_KEY,
-- and app/ai/retrieve.py embeds queries with the same model. 1536 output
-- dimensions keep document_chunks.embedding as vector(1536).
--
-- Vectors from the two models are not comparable, so existing chunks go.
-- No environment holds documents yet; if one ever does at upgrade time,
-- re-queue them so the worker re-embeds:
--   insert into ai._vectorizer_q_<id> (id, queued_at) select id, now() from documents;
update ai.vectorizer
set config = jsonb_set(
  config,
  '{embedding}',
  ai.embedding_litellm('gemini/gemini-embedding-001', 1536, api_key_name => 'GEMINI_API_KEY')
)
where name = 'document_chunks';

truncate document_chunks;
