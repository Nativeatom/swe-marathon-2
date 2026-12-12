/* /usr/local/bin/goose: starts the installed compiler, /opt/goose/goose, which only the goose group may run. This
   program is set-group-id goose, so a user starts the compiler through it with that group; started any way that drops
   the set-group-id (under a tracer, with no_new_privs, in a user namespace), it cannot start the compiler. It refuses
   such a start itself as well, and a start under a tracer even where the group was kept, and reports each start it
   refuses, and each the kernel refuses, to goose-audit's root-only log. */
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/un.h>
#include <unistd.h>

static const char compiler[] = "/opt/goose/goose";

/* One datagram to goose-audit, then a wait of at most half a second for its one-byte answer, so that this process is
   still there while goose-audit reads which program it is running; nothing where it is not listening. Where that
   bound cannot be set, the datagram says so and no answer is waited for: the start is refused either way, and this
   never waits without a bound. */
static void report(const char *what) {
    int fd = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    if (fd < 0) return;
    struct sockaddr_un own;
    memset(&own, 0, sizeof own);
    own.sun_family = AF_UNIX;
    if (bind(fd, (struct sockaddr *)&own, sizeof(sa_family_t)) != 0) {  /* an address of its own, for the answer */
        close(fd);
        return;
    }
    struct timeval wait = {0, 500000};
    int bounded = setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &wait, sizeof wait) == 0;
    char message[256];
    snprintf(message, sizeof message, "%s%s", what, bounded ? "" : " answer_wait=unavailable");
    struct sockaddr_un to;
    memset(&to, 0, sizeof to);
    to.sun_family = AF_UNIX;
    strcpy(to.sun_path, "/run/goose-audit/socket");
    if (sendto(fd, message, strlen(message), MSG_DONTWAIT | MSG_NOSIGNAL, (struct sockaddr *)&to, sizeof to) >= 0
        && bounded) {
        char answer;
        recv(fd, &answer, 1, 0);
    }
    close(fd);
}

/* A number field of /proc/self/status, or -1. */
static long status_field(const char *name) {
    FILE *status = fopen("/proc/self/status", "re");
    if (!status) return -1;
    char line[256];
    long value = -1;
    size_t length = strlen(name);
    while (fgets(line, sizeof line, status)) {
        if (strncmp(line, name, length) == 0) {
            value = strtol(line + length, NULL, 10);
            break;
        }
    }
    fclose(status);
    return value;
}

int main(int argc, char **argv) {
    (void)argc;
    struct stat installed;
    long tracer = status_field("TracerPid:"), no_new_privs = status_field("NoNewPrivs:");
    int grouped = stat(compiler, &installed) == 0 && getegid() == installed.st_gid;
    char what[160];
    if (tracer > 0 || no_new_privs > 0 || !grouped) {
        snprintf(what, sizeof what, "refused start: tracer=%ld no_new_privs=%ld goose_group=%d uid=%d",
                 tracer, no_new_privs, grouped, (int)getuid());
        report(what);
        fprintf(stderr, "goose: %s\n",
                tracer > 0 ? "refused: started under a tracer"
                : no_new_privs > 0 ? "refused: started with no_new_privs"
                : "refused: started without the goose group");
        return 127;
    }
    argv[0] = (char *)compiler;
    execv(compiler, argv);
    int failed = errno;
    snprintf(what, sizeof what, "refused start: the kernel refused it (%s) uid=%d", strerror(failed), (int)getuid());
    report(what);
    errno = failed;
    perror("goose");
    return 127;
}
