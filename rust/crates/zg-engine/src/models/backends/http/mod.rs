mod model;
mod response;
mod transport;

pub(crate) use model::HttpEmbeddingModel;
pub(in crate::models) use transport::HttpTransport;

#[cfg(test)]
mod tests;
