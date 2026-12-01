use async_trait::async_trait;

use super::{
    ResolvedSearchRoute, SearchHit, StageTraceCollector, code_slots, fill_slots, is_code,
    query_text,
};
use crate::{
    EngineError, EngineResult,
    api::context::result::RemoteRankingTrace,
    domain::{Content, model::RerankScore},
    models::RemoteReranker,
};

const SOURCE_BYTES: usize = 4096;
const MIN_SOURCE_BYTES: usize = 256;
// The service counts the query once per candidate. Use UTF-8 bytes as a conservative
// estimate, retaining a short snippet even when the estimate exceeds the target.
const REQUEST_TEXT_BYTES: usize = 100_000;

#[async_trait]
pub(in crate::pipelines::indexed_search) trait CodeReranker:
    Sync
{
    fn model(&self) -> &str;
    async fn scores(&self, query: &str, documents: &[String]) -> EngineResult<Vec<RerankScore>>;
}

#[async_trait]
impl CodeReranker for RemoteReranker {
    fn model(&self) -> &str {
        self.model()
    }

    async fn scores(&self, query: &str, documents: &[String]) -> EngineResult<Vec<RerankScore>> {
        self.scores(query, documents).await
    }
}

pub(in crate::pipelines::indexed_search) async fn rank_remote(
    mut hits: Vec<SearchHit>,
    routes: &[ResolvedSearchRoute],
    limit: usize,
    mut observation: Option<&mut StageTraceCollector>,
    ranker: &dyn CodeReranker,
) -> EngineResult<Vec<SearchHit>> {
    let (slots, visible) = code_slots(&hits, limit, observation.is_some());
    if visible == 0 {
        return Ok(fill_slots(hits, vec![], limit));
    }
    let mut code: Vec<_> = hits.extract_if(.., |hit| is_code(hit)).collect();
    let query = query_text(routes);
    let documents = documents(&code, query.len());
    let scores = ranker.scores(&query, &documents).await?;
    apply_scores(&mut code, scores)?;
    // Stable sort preserves the loaded RRF order on equal model scores.
    code.sort_by(|a, b| b.score.partial_cmp(&a.score).expect("finite model scores"));
    for (hit, rank) in code.iter_mut().zip(slots) {
        hit.rank = rank;
        if let Some(observation) = observation.as_deref_mut() {
            observation.static_rank(hit, rank);
        }
        if let Some(trace) = &mut hit.trace {
            trace.remote_ranking = Some(RemoteRankingTrace {
                model: ranker.model().to_owned(),
                score: hit.score,
                rank,
            });
        }
    }
    code.truncate(visible);
    Ok(fill_slots(hits, code, limit))
}

fn documents(hits: &[SearchHit], query_bytes: usize) -> Vec<String> {
    let mut fixed_bytes = query_bytes.saturating_mul(hits.len());
    let mut source_bytes = 0;
    let mut parts = Vec::with_capacity(hits.len());
    for hit in hits {
        let Content::Code(source) = hit.entity.content() else {
            unreachable!("only code entities are sent to the reranker");
        };
        let path = hit.file.relative_path().to_string_lossy();
        fixed_bytes = fixed_bytes.saturating_add(path.len() + 1);
        source_bytes += source.len().min(SOURCE_BYTES);
        parts.push((path, source));
    }
    let available = REQUEST_TEXT_BYTES.saturating_sub(fixed_bytes);
    // Apply the same cap to all candidates, irrespective of their incoming position.
    let cap = if source_bytes > available {
        (available / parts.len()).max(MIN_SOURCE_BYTES)
    } else {
        SOURCE_BYTES
    };
    parts
        .into_iter()
        .map(|(path, source)| {
            let prefix = &source[..source.floor_char_boundary(cap.min(source.len()))];
            format!("{path}\n{prefix}")
        })
        .collect()
}

fn apply_scores(code: &mut [SearchHit], scores: Vec<RerankScore>) -> EngineResult<()> {
    if scores.len() != code.len() {
        return Err(EngineError::internal(
            "reranker returned an incomplete candidate set",
        ));
    }
    let mut seen = vec![false; code.len()];
    for result in scores {
        let Some(hit) = code.get_mut(result.index) else {
            return Err(EngineError::internal(
                "reranker returned a candidate index out of range",
            ));
        };
        if std::mem::replace(&mut seen[result.index], true) || !result.score.is_finite() {
            return Err(EngineError::internal(
                "reranker returned duplicate indices or non-finite scores",
            ));
        }
        hit.score = f64::from(result.score);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::{Content, documents};
    use crate::pipelines::indexed_search::ranking::tests::fixture_hit;

    #[test]
    fn text_budget_preserves_paths_and_splits_source_on_character_boundaries() {
        let a = fixture_hit(
            "1",
            1,
            "a.rs",
            1.0,
            1,
            Content::Code("针".repeat(2000)),
            None,
        );
        let b = fixture_hit(
            "2",
            2,
            "b.rs",
            0.9,
            2,
            Content::Code("x".repeat(5000)),
            None,
        );
        let hits = [a, b];
        // Two copies of the query plus two five-byte headers leave 401 bytes per source.
        let docs = documents(&hits, 49_594);
        assert_eq!(
            docs,
            [
                format!("a.rs\n{}", "针".repeat(133)),
                format!("b.rs\n{}", "x".repeat(401))
            ]
        );
        // A conservative estimate must still send a snippet for every candidate.
        let docs = documents(&hits, 100_000);
        assert_eq!((docs[0].len(), docs[1].len()), (5 + 255, 5 + 256));
        let docs = documents(&hits, 10);
        assert_eq!((docs[0].len(), docs[1].len()), (5 + 4095, 5 + 4096));
    }
}
