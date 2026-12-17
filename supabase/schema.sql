CREATE TABLE IF NOT EXISTS public.ai_content_articles (
    id text PRIMARY KEY,
    url text NOT NULL UNIQUE,
    title text,
    source_name text,
    published_at text,
    collected_at timestamptz NOT NULL DEFAULT now(),
    keyword_score double precision NOT NULL DEFAULT 0,
    status text NOT NULL DEFAULT 'raw'
);

CREATE TABLE IF NOT EXISTS public.ai_content_generated_content (
    id text PRIMARY KEY,
    article_id text NOT NULL REFERENCES public.ai_content_articles(id) ON DELETE CASCADE,
    linkedin_pt text, linkedin_en text,
    hashtags_pt jsonb NOT NULL DEFAULT '[]'::jsonb,
    hashtags_en jsonb NOT NULL DEFAULT '[]'::jsonb,
    wp_title_pt text, wp_title_en text, wp_content_pt text, wp_content_en text,
    wp_slug text, wp_slug_pt text, wp_slug_en text,
    wp_meta_description_pt text, wp_meta_description_en text,
    wp_focus_keyword text, wp_focus_keyword_pt text, wp_focus_keyword_en text,
    wp_tags jsonb NOT NULL DEFAULT '[]'::jsonb,
    wp_tags_pt jsonb NOT NULL DEFAULT '[]'::jsonb,
    wp_tags_en jsonb NOT NULL DEFAULT '[]'::jsonb,
    strategic_insight text, business_application text,
    created_at timestamptz NOT NULL DEFAULT now(),
    mode text NOT NULL DEFAULT 'draft',
    wp_media_id bigint,
    wp_post_id_pt bigint, wp_post_url_pt text,
    wp_post_id_en bigint, wp_post_url_en text
);

CREATE INDEX IF NOT EXISTS idx_ai_content_articles_status ON public.ai_content_articles(status);
CREATE INDEX IF NOT EXISTS idx_ai_content_articles_collected_at ON public.ai_content_articles(collected_at DESC);
CREATE INDEX IF NOT EXISTS idx_ai_content_generated_article_id ON public.ai_content_generated_content(article_id);

ALTER TABLE public.ai_content_articles
    DROP CONSTRAINT IF EXISTS ai_content_articles_status_check;
ALTER TABLE public.ai_content_articles
    ADD CONSTRAINT ai_content_articles_status_check
    CHECK (status IN ('raw', 'processed', 'discarded', 'failed', 'publishing', 'review_required'));

ALTER TABLE public.ai_content_articles ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ai_content_generated_content ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.ai_content_articles FROM anon, authenticated;
REVOKE ALL ON public.ai_content_generated_content FROM anon, authenticated;
