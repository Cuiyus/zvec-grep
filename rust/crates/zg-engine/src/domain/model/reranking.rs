//! The Qwen-compatible rerank endpoint shares the embedding service's origin.

use crate::{EngineError, EngineResult};

pub(crate) const QWEN_RERANK_MODEL: &str = "qwen3.7-text-rerank";
pub(crate) const QWEN_EMBEDDING_REF: &str = "qwen/qwen3.7-text-embedding";

pub(crate) fn rerank_endpoint(endpoint: &str) -> EngineResult<reqwest::Url> {
    let invalid = || {
        EngineError::invalid_argument(
            "Expected an HTTPS Qwen API base, embedding or rerank endpoint without credentials, query or fragment",
        )
    };
    let mut url = reqwest::Url::parse(endpoint.trim()).map_err(|_| invalid())?;
    if url.scheme() != "https"
        || url.host().is_none()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.query().is_some()
        || url.fragment().is_some()
    {
        return Err(invalid());
    }
    let path = url.path().trim_end_matches('/');
    let base = path
        .strip_suffix("/embeddings")
        .or_else(|| path.strip_suffix("/reranks"))
        .unwrap_or(path);
    let path = if let Some(prefix) = base.strip_suffix("/compatible-mode/v1") {
        format!("{prefix}/compatible-api/v1/reranks")
    } else if base.ends_with("/v1") {
        format!("{base}/reranks")
    } else {
        return Err(invalid());
    };
    url.set_path(&path);
    Ok(url)
}

/// Original candidate position and its relevance score.
#[derive(Clone, Copy, Debug, PartialEq)]
pub(crate) struct RerankScore {
    pub index: usize,
    pub score: f32,
}
