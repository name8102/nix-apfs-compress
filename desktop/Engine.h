#pragma once
#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    int64_t files, allocated, compressed, compressedBytes, recentBytes;
    int64_t candidates, saving, shared, errors, skipped;
    bool canWrite, bundle;
    int32_t device;
    uint64_t rootID;
    // Nonzero only when comparison selected the Contents exchange boundary.
    uint64_t originalContents, compressedContents;
    char mount[1024];
    char failure[1024];
} ACReport;

typedef struct ACPlan ACPlan;
typedef bool (^ACProgress)(int64_t files, int64_t bytes);
typedef void (^ACGroup)(const char *name, int64_t allocated, int64_t saving);
// Only the inode, content version and block counts are needed for later checks.
typedef void (^ACMarker)(uint64_t inode, int64_t size, int64_t sec, int64_t ns,
                         int64_t blocks, int64_t saving);

ACPlan *ac_plan(void);
void ac_release(ACPlan *plan);
// Cross-check all open inodes on the target device, independent of path rendering.
bool ac_passive(int pid, const char *app, const char *file, uint32_t device, uint64_t inode, bool mapped, bool readOnly);
bool ac_busy(const ACPlan *plan, const uint64_t *inodes, int count);
// A null plan inventories metadata only. A preparation pass builds an in-memory
// allowlist; a write can never add entries. Bundle exports require a NEW path.
bool ac_scan(const char *path, ACPlan *plan, int days, bool writable, ACReport *report,
             ACProgress progress, ACGroup group, ACMarker marker);
bool ac_apply(const char *path, const ACPlan *plan, const char *newCopy, bool installing, ACReport *report,
              ACProgress progress, ACMarker marker);

// Compare a staged app and recheck both inode trees on each side of a swap.
bool ac_compare(const char *path, const char *copy, ACPlan *plan, bool preserveRoot, ACReport *r);
typedef enum { ACBefore, ACExchanged, ACRestored } ACPosition;
bool ac_recheck(const char *path, const char *copy, const ACPlan *plan, ACPosition position, ACReport *r);

typedef struct {
    int days;
    int64_t modified, replaced, metadata;
    bool complete;
} ACActivity;
typedef struct ACAdminSession ACAdminSession;
ACAdminSession *ac_admin_create(const char *tool, bool batch);
void ac_admin_close(ACAdminSession *session);
bool ac_admin_add(ACAdminSession *session, const char *name, int32_t device, uint64_t root, uint64_t contents);
// Authenticate and wait for Ready without requesting work. A failed
// session cannot start a second prompt, even if a caller retries.
int ac_admin_start(ACAdminSession *session);
int ac_admin_run(ACAdminSession *session, unsigned index, void (^event)(const char *line));
ACActivity ac_activity(const char *path, bool (^cancelled)(void));

#ifdef __cplusplus
}
#endif
