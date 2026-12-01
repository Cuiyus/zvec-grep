use std::time::Duration;

use reqwest::{Url, header::HeaderValue};
use serde::Deserialize;
use serde_json::json;
use tokio_util::sync::CancellationToken;

use crate::{
    EngineError, EngineResult,
    domain::model::{RerankScore, reranking::QWEN_RERANK_MODEL},
    models::{ModelError, backends::http::HttpTransport},
};

pub(in crate::models) struct QwenRerank {
    transport: HttpTransport,
}

impl QwenRerank {
    pub(in crate::models) fn new(endpoint: Url, key: &str) -> EngineResult<Self> {
        let key = key.trim();
        if key.is_empty() {
            return Err(EngineError::permission_denied(
                "Qwen reranking requires a Qwen API key",
            ));
        }
        let mut authorization = HeaderValue::from_str(&format!("Bearer {key}"))
            .map_err(|_| EngineError::invalid_argument("Invalid Qwen API key"))?;
        authorization.set_sensitive(true);
        let transport = HttpTransport::new(
            "rerank",
            endpoint,
            Some(authorization),
            Duration::from_secs(60),
        )
        .map_err(ModelError::into_engine_error)?;
        Ok(Self { transport })
    }

    pub(in crate::models) async fn scores(
        &self,
        query: &str,
        documents: &[String],
        signal: Option<&CancellationToken>,
    ) -> EngineResult<Vec<RerankScore>> {
        if documents.is_empty() {
            return Ok(Vec::new());
        }
        // Scores from separate requests cannot be compared.
        if documents.len() > 500 {
            return Err(EngineError::invalid_argument(format!(
                "Qwen reranking accepts at most 500 candidates per query, received {}",
                documents.len()
            )));
        }
        let body = json!({"model": QWEN_RERANK_MODEL, "query": query, "documents": documents, "top_n": documents.len(), "return_documents": false});
        let bytes = self
            .transport
            .post(&body, signal, None)
            .await
            .map_err(ModelError::into_engine_error)?;
        parse_scores(&bytes, documents.len())
    }
}

#[derive(Deserialize)]
struct Response {
    results: Vec<Item>,
}

#[derive(Deserialize)]
struct Item {
    index: usize,
    relevance_score: f32,
}

fn parse_scores(bytes: &[u8], count: usize) -> EngineResult<Vec<RerankScore>> {
    let invalid = || {
        EngineError::internal(
            "Invalid Qwen rerank results: expected one finite score per candidate index",
        )
    };
    // The provider body can echo credentials or input text; never attach it to errors.
    let response: Response = serde_json::from_slice(bytes).map_err(|_| invalid())?;
    if response.results.len() != count {
        return Err(invalid());
    }
    let mut seen = vec![false; count];
    response
        .results
        .into_iter()
        .map(|item| {
            let seen = seen.get_mut(item.index).ok_or_else(invalid)?;
            if std::mem::replace(seen, true) || !item.relevance_score.is_finite() {
                return Err(invalid());
            }
            Ok(RerankScore {
                index: item.index,
                score: item.relevance_score,
            })
        })
        .collect()
}

#[cfg(test)]
mod tests;
