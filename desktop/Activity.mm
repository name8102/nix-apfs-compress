#include "Engine.h"
#import <Foundation/Foundation.h>
#include <CoreServices/CoreServices.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <initializer_list>

// A finite history query, not a daemon. Never retain file names or interpret
// a clone event as a write to its source.
ACActivity ac_activity(const char *path, bool (^cancelled)(void))
{
    @autoreleasepool {
        __block ACActivity result{};
        struct stat st{};
        struct statfs fs{};
        if (lstat(path, &st) || !S_ISDIR(st.st_mode) || statfs(path, &fs)) return result;
        auto uuid = FSEventsCopyUUIDForDevice(st.st_dev);
        if (!uuid) return result;
        CFRelease(uuid);
        FSEventStreamEventId since = 0;
        for (int days : {14, 7, 3, 1}) {
            since = FSEventsGetLastEventIdForDeviceBeforeTime(st.st_dev, time(nullptr) - days * 86400);
            if (since) { result.days = days; break; }
        }
        if (!since) return result;
        NSString *relative = @(path);
        NSString *mount = @(fs.f_mntonname);
        if ([relative isEqualToString:mount]) relative = @"";
        else if ([relative hasPrefix:[mount stringByAppendingString:@"/"]])
            relative = [relative substringFromIndex:mount.length + 1];
        else if ([mount isEqualToString:@"/System/Volumes/Data"] || [mount isEqualToString:@"/"])
            relative = [relative substringFromIndex:1];
        else return result;

        auto done = dispatch_semaphore_create(0);
        auto queue = dispatch_queue_create("app.apfscompact.events", DISPATCH_QUEUE_SERIAL);
        __block bool lost = false;
        __block bool finished = false;
        auto callback = ^(ConstFSEventStreamRef, size_t count, void *,
                          const FSEventStreamEventFlags *flags, const FSEventStreamEventId *ids) {
            for (size_t i = 0; i < count && !finished; ++i) {
                auto f = flags[i];
                if (f & (kFSEventStreamEventFlagMustScanSubDirs | kFSEventStreamEventFlagUserDropped
                    | kFSEventStreamEventFlagKernelDropped | kFSEventStreamEventFlagEventIdsWrapped
                    | kFSEventStreamEventFlagRootChanged | kFSEventStreamEventFlagUnmount)) lost = true;
                if (f & kFSEventStreamEventFlagHistoryDone) {
                    finished = true;
                    dispatch_semaphore_signal(done);
                    break;
                }
                if (ids[i] <= since) continue;
                if (f & kFSEventStreamEventFlagItemModified) ++result.modified;
                if (f & (kFSEventStreamEventFlagItemCreated | kFSEventStreamEventFlagItemRemoved
                    | kFSEventStreamEventFlagItemRenamed)) ++result.replaced;
                if (f & kFSEventStreamEventFlagItemXattrMod) ++result.metadata;
            }
        };
        using Block = decltype(callback);
        FSEventStreamContext context{0, (__bridge void *)callback, CFRetain, CFRelease, nullptr};
        auto call = [](ConstFSEventStreamRef stream, void *ctx, size_t n, void *paths,
                       const FSEventStreamEventFlags *flags, const FSEventStreamEventId *ids) {
            ((__bridge Block)ctx)(stream, n, paths, flags, ids);
        };
        auto stream = FSEventStreamCreateRelativeToDevice(nullptr, call, &context, st.st_dev,
            (__bridge CFArrayRef)@[relative], since, 0.1,
            kFSEventStreamCreateFlagFileEvents | kFSEventStreamCreateFlagFullHistory);
        if (!stream) return result;
        FSEventStreamSetDispatchQueue(stream, queue);
        if (FSEventStreamStart(stream)) {
            for (int i = 0; i < 240 && !cancelled(); ++i)
                if (!dispatch_semaphore_wait(done, dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_MSEC * 200))) break;
            FSEventStreamStop(stream);
        }
        FSEventStreamInvalidate(stream);
        FSEventStreamRelease(stream);
        dispatch_sync(queue, ^{});
        struct stat now{};
        result.complete = finished && !lost && !lstat(path, &now)
            && st.st_dev == now.st_dev && st.st_ino == now.st_ino;
        return result;
    }
}
