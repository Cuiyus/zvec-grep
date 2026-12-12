"""Prepare an independent SWE-QA diagnostic extension using pinned references.

Run with Python 3.12 or 3.13. Inputs and cached references must stay outside
the indexed repositories. No product search results are used in this script.
"""
import argparse
import ast
import concurrent.futures
from hashlib import sha256
import json
from pathlib import Path
import subprocess

OUT = Path(__file__).resolve().parent / 'swe'
LOCK = Path('benchmarks/zg-retrieval/data/source.lock.json')
REV = 'c13deac7a0d99b0ca2e593e004c4739475785b08'
BENCH = 'peng-weihan/SWE-QA-Bench'

# Manual source annotations, made without any retrieval results. Give a reason
# per group of directly relevant definitions. Assertions below resolve names
# against the locked Git object rather than a product parser or its entities.
ANNOTATIONS = {
    'reflex:2': [
        ('reflex/components/component.py', 'Component.__repr__ Component.render Component.__str__',
         'The two conversion methods use the render tree and JSX compiler respectively.'),
    ],
    'reflex:12': [
        ('reflex/compiler/compiler.py', '_compile_document_root compile_document_root',
         'Compiler call and file generation around the document template.'),
        ('reflex/compiler/templates.py', 'app_root_template',
         'Imports the Layout export from the generated document.'),
        ('reflex/app.py', 'App._compile', 'Delegates document compilation.'),
    ],
    'reflex:24': [
        ('reflex/components/core/clipboard.py', 'Clipboard._render Clipboard.add_hooks',
         'Targets become the fragment key and identify paste listeners.'),
    ],
    'sqlfluff:12': [
        ('src/sqlfluff/dialects/dialect_bigquery.py', 'ReplaceClauseSegment',
         'The original SELECT REPLACE grammar composes Sequence and Delimited.'),
        ('src/sqlfluff/core/parser/grammar/delimited.py', 'Delimited.match',
         'Delimiter matching stops on failed elements.'),
        ('src/sqlfluff/core/parser/grammar/sequence.py', 'Sequence.match',
         'Strict sequences return an empty match on failure.'),
        ('src/sqlfluff/core/parser/segments/base.py', 'BaseSegment.match',
         'Propagates the failed grammar match to wrap.'),
        ('src/sqlfluff/core/parser/match_result.py', 'MatchResult.wrap',
         'Empty matches remain empty.'),
    ],
    'sqlfluff:24': [
        ('src/sqlfluff/cli/formatters.py',
         'OutputStreamFormatter.dispatch_persist_filename OutputStreamFormatter.format_filename',
         'The caller gates skipped messages and the callee formats a filename.'),
    ],
    'sqlfluff:36': [
        ('src/sqlfluff/dialects/dialect_hive.py', 'FunctionSegment RowFunctionContentsSegment',
         'The special function branch and row contents grammar distinguish AS ROW.'),
    ],
    'conan:24': [
        ('test/integration/remote/download_retries_test.py', 'TestDownloadRetries.test_recipe_download_retry',
         'Declares the nested BuggyRequester and verifies the attempts.'),
        ('conan/internal/rest/file_downloader.py', 'FileDownloader.download FileDownloader._download_file',
         'Maps failures to exception types and retries eligible download errors.'),
    ],
    'conan:36': [
        ('conan/internal/graph/graph_builder.py', 'DepsGraphBuilder._resolved_system',
         'The version-range and exact-version branches differ in revision handling.'),
        ('test/integration/graph/test_platform_requires.py',
         'TestPlatformRequires.test_platform_requires_range TestPlatformRequires.test_consumer_resolved_revision',
         'Separate tests for the two components. No combined assertion is claimed.'),
    ],
    'conan:0': [
        ('conan/tools/apple/apple.py', '_to_apple_arch to_apple_arch XCRun._invoke',
         'The conversion and the SDK flag builder show the absence of a direct architecture argument.'),
    ],
    'pylint:36': [
        ('pylint/lint/pylinter.py', 'PyLinter._astroid_module_checker PyLinter.check_astroid_module PyLinter._check_astroid_module',
         'Initializes the AST walker and dispatches module checks.'),
        ('pylint/utils/ast_walker.py', 'ASTWalker.add_checker ASTWalker.walk',
         'Registers the constant checker and invokes visitors.'),
        ('pylint/checkers/variables.py', 'VariablesChecker.visit_const VariablesChecker._store_type_annotation_node',
         'Consumes constants inside annotation contexts.'),
        ('pylint/checkers/utils.py', 'is_node_in_type_annotation_context',
         'Checks whether the constant is in an annotation.'),
    ],
    'pylint:0': [
        ('pylint/extensions/private_import.py',
         'PrivateImportChecker.__init__ PrivateImportChecker._get_type_annotation_names PrivateImportChecker._populate_type_annotations',
         'Initializes, checks and populates the type annotation cache.'),
    ],
    'pylint:12': [
        ('pylint/checkers/classes/class_checker.py',
         'ClassChecker._check_in_slots ClassChecker._check_declare_non_slot ClassChecker._has_valid_slots',
         'Checks inherited slots and special treatment of dynamic attributes.'),
        ('tests/functional/a/assigning/assigning_non_slot.py', 'Empty Good',
         'The unrestricted base and its slotted subclass illustrate the allowed assignment.'),
    ],
    'sympy:0': [
        ('sympy/polys/domains/mpelements.py', 'RealElement',
         'Inherits the numeric representation and provides its algebraic parent.'),
        ('sympy/polys/domains/domainelement.py', 'DomainElement',
         'Defines the domain parent protocol.'),
    ],
    'sympy:12': [
        ('sympy/utilities/autowrap.py', 'CodeWrapper.wrap_code CodeWrapper._process_files CodeWrapError',
         'The compilation wrapper converts command failures to CodeWrapError and cleans up.'),
    ],
    'sympy:24': [
        ('sympy/core/relational.py', 'GreaterThan Relational.__bool__',
         'The non-strict inequality uses the inherited boolean conversion that raises TypeError.'),
    ],
    'xarray:12': [
        ('xarray/coding/cftimeindex.py', 'CFTimeIndex.__rsub__',
         'Reverse subtraction maps out-of-range errors to the documented ValueError.'),
        ('xarray/tests/test_cftimeindex.py', 'test_distant_cftime_datetime_sub_cftimeindex',
         'The documented distant-date case asserts the expected message.'),
    ],
    'xarray:24': [
        ('xarray/core/indexing.py', 'CopyOnWriteArray',
         'This wrapper implements both lazy reads and copy-before-write paths.'),
    ],
    'xarray:36': [
        ('xarray/backends/lru_cache.py', 'LRUCache._enforce_size_limit',
         'Removes the oldest item before invoking the optional callback.'),
        ('xarray/backends/file_manager.py', 'FILE_CACHE',
         'The concrete on-evict callback closes the file handle.'),
    ],
    'astropy:24': [
        ('astropy/io/fits/hdu/base.py', '_BaseHDU._readfrom_internal _CorruptedHDU _ValidHDU',
         'The checksum guard and both HDU categories explain the verification boundary.'),
    ],
    'astropy:36': [
        ('astropy/logger.py', 'AstropyLogger.log_to_file AstropyLogger._set_defaults',
         'Both FileHandler creation sites apply the configured encoding or default.'),
        ('astropy/tests/test_logger.py', 'test_log_to_file_encoding',
         'Confirms the platform encoding fallback.'),
    ],
    'astropy:0': [
        ('astropy/utils/iers/tests/test_leap_second.py',
         'TestDefaultAutoOpen.setup_method TestDefaultAutoOpen.test_system_file_used_if_not_expired',
         'Creates the threshold and skips the test for a stale system file.'),
        ('astropy/utils/iers/iers.py', 'LeapSeconds.auto_open',
         'Stops at an acceptable source using the same expiration threshold.'),
    ],
    'matplotlib:36': [
        ('lib/matplotlib/lines.py', 'AxLine.get_transform',
         'Maps the defining points before computing clipped line endpoints.'),
    ],
    'matplotlib:0': [
        ('lib/matplotlib/backends/backend_pgf.py',
         'LatexManager._expect LatexManager._expect_prompt LatexManager._setup_latex_process LatexManager._get_box_metrics',
         'Initialization and query-response paths share the blocking synchronization helper.'),
    ],
    'matplotlib:12': [
        ('lib/matplotlib/patches.py', '_Style.__new__',
         'Parses the style and arguments, handles errors and constructs the selected class.'),
    ],
    'streamlink:1': [
        ('src/streamlink/plugins/pluto.py',
         'Pluto._get_api_data Pluto._get_streams Pluto._get_streams_live Pluto._get_streams_series Pluto._get_streams_movies',
         'Shared API handling and the content dispatcher with its three stream paths.'),
    ],
    'streamlink:12': [
        ('src/streamlink/webbrowser/cdp/devtools/network.py',
         'WebSocketWillSendHandshakeRequest.from_json RequestId.from_json MonotonicTime.from_json TimeSinceEpoch.from_json WebSocketRequest.from_json',
         'The event delegates JSON conversion to each field type.'),
    ],
    'django:12': [
        ('django/db/migrations/migration.py', 'Migration.__init__',
         'Copies dependency declarations to the migration instance.'),
        ('django/db/migrations/loader.py',
         'MigrationLoader.build_graph MigrationLoader.add_internal_dependencies MigrationLoader.add_external_dependencies MigrationLoader.check_key MigrationLoader.check_consistent_history',
         'Loads the dependency edges and checks applied history.'),
        ('django/db/migrations/graph.py',
         'MigrationGraph.validate_consistency MigrationGraph.ensure_not_cyclic MigrationGraph.forwards_plan MigrationGraph.iterative_dfs',
         'Validates nodes and orders prerequisites before dependents.'),
        ('django/db/migrations/executor.py', 'MigrationExecutor.migration_plan MigrationExecutor.migrate',
         'Uses the ordered graph plan to apply migrations.'),
    ],
    'django:24': [
        ('tests/force_insert_update/models.py', 'Counter', 'Declares the uncustomized fields.'),
        ('tests/force_insert_update/tests.py', 'ForceTests.test_force_update',
         'Shows the invalid combinations and duplicate insert case.'),
        ('django/db/models/base.py', 'Model.save Model._validate_force_insert Model._save_table',
         'Enforces the flags and executes the save path.'),
    ],
    'requests:24': [
        ('src/requests/models.py',
         'PreparedRequest.prepare PreparedRequest.prepare_body PreparedRequest.prepare_auth PreparedRequest.prepare_hooks',
         'Orders the body, authentication and hook preparation.'),
        ('src/requests/auth.py', 'HTTPDigestAuth.__call__',
         'An authenticator can register response hooks.'),
    ],
    'requests:36': [
        ('src/requests/exceptions.py', 'ProxyError ConnectionError RequestException',
         'The three library-defined levels of the proxy error hierarchy.'),
        ('src/requests/adapters.py', 'HTTPAdapter.send',
         'Translates both direct and wrapped transport errors.'),
    ],
}

SKIPS = {
    'reflex:0': 'The reference describes a production Root, but matching Root classes are test fixtures.',
    'reflex:1': 'Positioning behavior is implemented in the external frontend rather than in this Python snapshot.',
    'streamlink:0': 'SegmentPrefetch occurs in fixtures rather than the production location described by the reference.',
}


def digest(value):
    if isinstance(value, str):
        value = value.encode('utf-8')
    return sha256(value).hexdigest()


def fetch(repository, revision, path):
    cache = OUT / 'cache' / repository / revision / path
    if not cache.is_file():
        cache.parent.mkdir(parents=True, exist_ok=True)
        raw = subprocess.check_output(
            ['curl', '-fsSL', '--retry', '3', '--max-time', '120',
             f'https://raw.githubusercontent.com/{repository}/{revision}/{path}'])
        cache.write_bytes(raw)
    return cache.read_bytes()


def questions(lock):
    def source(path):
        rows = [json.loads(line) for line in fetch(BENCH, REV, path).splitlines()]
        for task in lock['tasks']:
            if task['source_file'] != path:
                continue
            qa = rows[task['source_index']]
            assert digest(qa['question']) == task['query_sha256'], task['task_id']
            assert digest(qa['answer']) == task['reference_answer_sha256'], task['task_id']
        return (Path(path).stem, rows)

    assert lock['source']['benchmark_revision'] == REV
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        return dict(pool.map(source, sorted({t['source_file'] for t in lock['tasks']})))


def definitions(blob):
    tree = ast.parse(blob)
    def walk(node, prefix=''):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                name = prefix + child.name
                yield name, child
                yield from walk(child, name + '.')
            elif isinstance(child, ast.AnnAssign) and isinstance(child.target, ast.Name):
                yield prefix + child.target.id, child
            else:
                yield from walk(child, prefix)
    return list(walk(tree))


def targets(task_id, repository, revision, corpus):
    files, entities = {}, []
    root = corpus / repository.replace('/', '__')
    if subprocess.check_output(['git', '-C', root, 'rev-parse', 'HEAD']).decode().strip() != revision:
        raise ValueError(f'Unexpected revision in {repository}')
    for path, names, reason in ANNOTATIONS[task_id]:
        blob = subprocess.check_output(['git', '-C', root, 'show', f'{revision}:{path}'])
        if (root / path).read_bytes() != blob:
            raise ValueError(f'Source mismatch for {path}')
        file_id = 'file-' + digest(repository + ':' + path)[:24]
        files[path] = dict(id=file_id, path=path, bytes=len(blob), sha256=digest(blob),
                           file_sha256=digest(blob), reason=reason)
        lines = blob.splitlines(keepends=True)
        defs = definitions(blob)
        for name in names.split():
            matches = [node for symbol, node in defs if symbol == name]
            if len(matches) != 1:
                raise ValueError(f'{task_id}: {path} {name} has {len(matches)} definitions')
            node = matches[0]
            start, end = node.lineno, node.end_lineno
            lo = sum(map(len, lines[:start-1])) + node.col_offset
            hi = sum(map(len, lines[:end-1])) + node.end_col_offset
            span_id = 'entity-' + digest(f'{file_id}:{lo}:{hi}')[:24]
            entities.append(dict(id=span_id, source_id=span_id, path=path,
                                 symbol=name, file_target_id=file_id, file_sha256=digest(blob),
                                 start_line=start, end_line=end, start_byte=lo, end_byte=hi,
                                 sha256=digest(blob[lo:hi]), reason=reason))
    return list(files.values()), entities


def prepare(lock, rows, corpus):
    original = {t['task_id'] for t in lock['tasks']}
    sources = {Path(t['source_file']).stem: t for t in lock['tasks']}
    records = {}
    for position, (repo, source) in enumerate(sources.items()):
        repository, revision = source['repository'], source['repository_commit']
        source_file = source['source_file']
        for offset in range(3 if position < 8 else 2):
            start = 12 * ((position + offset) % 4)
            index = next(i for i in range(start, start + 12)
                         if f'{repo}:{i}' not in original | SKIPS.keys())
            qa = rows[repo][index]
            task_id = f'{repo}:{index}'
            files, entities = targets(task_id, repository, revision, corpus)
            records[task_id] = dict(
                task_id=task_id, query=qa['question'], query_sha256=digest(qa['question']),
                source_file=source_file, source_index=index,
                source_sha256=digest(fetch(BENCH, REV, source_file)),
                reference_answer_sha256=digest(qa['answer']),
                repository=repository, repository_commit=revision,
                file_targets=files, entity_targets=entities,
            )
    if set(records) != set(ANNOTATIONS) or len(records) != 30:
        raise ValueError('Frozen selection changed')
    return dict(
        suite='sweqa-extra30', schema_version=1, benchmark=BENCH, benchmark_revision=REV,
        selection='In source-lock repository order, sample three blocks for the first eight repositories, two for the remaining three. Rotate through 12-row blocks starting at the repository position modulo four. Take the first non-original, non-excluded question in each block.',
        excluded=SKIPS,
        scope='Diagnostic only. The upstream benchmark publishes questions and answers. The added locations are source-checked annotations of direct Python definitions and cited tests. Examples of parallel behavior, indirect helpers, external implementations and general background are outside this annotation scope. Completeness and independent review remain unverified.',
        spans='CPython AST definition bodies from def, class or annotated assignment through the last syntax token. Decorators excluded. Lines inclusive. Byte end exclusive.',
        tasks=records,
    )


if __name__ == '__main__':
    args = argparse.ArgumentParser()
    args.add_argument('--lock', type=Path, default=LOCK)
    args.add_argument('--corpus', type=Path, required=True,
                      help='Parent of owner__repo folders checked out at the source lock commits')
    options = args.parse_args()
    lock = json.loads(options.lock.read_bytes())
    rows = questions(lock)
    result = prepare(lock, rows, options.corpus)
    data = json.dumps(result, indent=2, ensure_ascii=False) + '\n'
    path = OUT / 'extra.json'
    if path.exists() and path.read_bytes() != data.encode('utf-8'):
        raise ValueError('The frozen extension differs. Use a separate directory for a new version.')
    path.write_bytes(data.encode('utf-8'))
    print(path, digest(data), len(result['tasks']), 'questions')
