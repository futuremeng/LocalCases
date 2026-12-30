use serde::{Deserialize, Serialize};
use std::{fs::read_to_string, sync::LazyLock};

pub static CONFIG: LazyLock<Config> = LazyLock::new(Config::load_config);

#[derive(Debug, Serialize, Deserialize)]
pub struct Config {
    pub db: String,
    pub index_path: String,
    pub index_with_full_text: bool,
    pub addr: String,
    pub raw_data_path: Option<String>,
    pub export_limit: Option<usize>,
    pub max_results: Option<usize>,
    /// 案级 facet 映射文件（case-groups.jsonl，离线批处理产物，2026-12-30）。
    /// 未配置时 case_group 过滤不可用（API 返回 400）。
    #[serde(default)]
    pub case_group_map: Option<String>,
    /// Facet groups the search page shows when the request named none. Default:
    /// court, year, case_type, procedure_group. `law` over the full corpus adds
    /// ~2.5 s to every page, so it is not in the default set.
    #[serde(default)]
    pub page_facets: Option<Vec<String>>,
    /// Facet buckets per group on the search page (API default stays 20).
    #[serde(default)]
    pub page_facet_size: Option<usize>,
    #[cfg(feature = "vsearch")]
    pub qdrant_grpc: String,
    #[cfg(feature = "vsearch")]
    pub embedding_model: u8,
    #[cfg(feature = "vsearch")]
    pub collection_name: String,
}

impl Config {
    fn load_config() -> Config {
        // LOCALCASES_CONFIG 环境变量优先（desktop shell 用），其次命令行参数，
        // 最后二进制旁 config.toml（2026-12-30 两仓合一：Mac 系装载序保留）
        let cfg_file = std::env::var("LOCALCASES_CONFIG")
            .ok()
            .filter(|p| !p.trim().is_empty())
            .or_else(|| std::env::args().nth(1))
            .unwrap_or_else(|| "config.toml".to_owned());
        let config: Config = basic_toml::from_str(&read_to_string(cfg_file).unwrap()).unwrap();
        config
    }
}
