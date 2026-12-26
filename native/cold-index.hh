#pragma once
#include <sqlite3.h>
#include <optional>

namespace cold {

// This is a disposable memo of encoder results, never a source of trusted
// content, paths or metadata. Positive hits never authorise a replacement.
class Index {
    using DB = std::unique_ptr<sqlite3, decltype(&sqlite3_close)>;
    using Stmt = std::unique_ptr<sqlite3_stmt, decltype(&sqlite3_finalize)>;
    DB db{nullptr, sqlite3_close};
    Stmt get{nullptr, sqlite3_finalize}, put{nullptr, sqlite3_finalize};
    bool changed = false;

    void require(int rc) const
    {
        if (rc != SQLITE_OK) throw std::runtime_error(sqlite3_errstr(rc));
    }

    void exec(const char *sql) { require(sqlite3_exec(db.get(), sql, nullptr, nullptr, nullptr)); }

    void prepare(Stmt &dest, const char *sql)
    {
        sqlite3_stmt *stmt = nullptr;
        require(sqlite3_prepare_v2(db.get(), sql, -1, &stmt, nullptr));
        dest.reset(stmt);
    }

    void bind(sqlite3_stmt *stmt, const struct stat &s)
    {
        require(sqlite3_reset(stmt));
        require(sqlite3_bind_int64(stmt, 1, s.st_ino));
        require(sqlite3_bind_int64(stmt, 2, s.st_ctimespec.tv_sec));
        require(sqlite3_bind_int64(stmt, 3, s.st_ctimespec.tv_nsec));
        require(sqlite3_bind_int64(stmt, 4, s.st_mtimespec.tv_sec));
        require(sqlite3_bind_int64(stmt, 5, s.st_mtimespec.tv_nsec));
        require(sqlite3_bind_int64(stmt, 6, s.st_size));
        require(sqlite3_bind_int64(stmt, 7, s.st_blocks));
    }

public:
    explicit Index(const char *path)
    {
        if (!*path) return;
        sqlite3 *handle = nullptr;
        auto rc = sqlite3_open_v2(path, &handle, SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE
            | SQLITE_OPEN_NOFOLLOW, nullptr);
        db.reset(handle);
        require(rc);
        exec("PRAGMA trusted_schema=OFF; BEGIN IMMEDIATE;"
             "CREATE TABLE IF NOT EXISTS memo(ino INTEGER PRIMARY KEY,cs,cn,ms,mn,size,blocks,saving,at);");
        prepare(get, "SELECT saving FROM memo WHERE ino=? AND cs=? AND cn=? AND ms=? AND mn=?"
                     " AND size=? AND blocks=?");
        prepare(put, "INSERT OR REPLACE INTO memo VALUES(?,?,?,?,?,?,?,?,strftime('%s','now'))");
    }

    std::optional<uint64_t> lookup(const struct stat &s)
    {
        if (!db) return {};
        bind(get.get(), s);
        int rc = sqlite3_step(get.get());
        if (rc == SQLITE_DONE) return {};
        if (rc != SQLITE_ROW) require(rc);
        auto n = sqlite3_column_int64(get.get(), 0);
        require(sqlite3_reset(get.get()));
        if (n < 0 || n > s.st_blocks * 512 || n % 4096) return {};
        return n;
    }

    void remember(const struct stat &s, uint64_t saving)
    {
        if (!db) return;
        bind(put.get(), s);
        require(sqlite3_bind_int64(put.get(), 8, saving));
        int rc = sqlite3_step(put.get());
        if (rc != SQLITE_DONE) require(rc);
        changed = true;
    }

    void finish()
    {
        if (!db) return;
        if (changed) exec("DELETE FROM memo WHERE at < strftime('%s','now','-90 days')");
        exec("COMMIT");
    }
};
}
