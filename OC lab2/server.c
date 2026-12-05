#define _POSIX_C_SOURCE 200809L

#include <arpa/inet.h>
#include <errno.h>
#include <netinet/in.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/select.h>
#include <sys/socket.h>
#include <unistd.h>

#define PORT 8080
#define BACKLOG 16
#define BUFFER_SIZE 4096

static volatile sig_atomic_t g_was_sighup = 0;
static volatile sig_atomic_t g_stop_requested = 0;
static sigset_t g_original_mask;

static void signal_handler(int signal_number)
{
    if (signal_number == SIGHUP) {
        g_was_sighup = 1;
    } else if (signal_number == SIGINT) {
        g_stop_requested = 1;
    }
}

static int setup_signals(sigset_t *wait_mask)
{
    sigset_t blocked_mask;
    struct sigaction action;

    sigemptyset(&blocked_mask);
    sigaddset(&blocked_mask, SIGHUP);
    sigaddset(&blocked_mask, SIGINT);

    if (sigprocmask(SIG_BLOCK, &blocked_mask, &g_original_mask) == -1) {
        perror("sigprocmask");
        return -1;
    }

    *wait_mask = g_original_mask;
    sigdelset(wait_mask, SIGHUP);
    sigdelset(wait_mask, SIGINT);

    memset(&action, 0, sizeof(action));
    action.sa_handler = signal_handler;
    sigemptyset(&action.sa_mask);
    action.sa_flags = 0;

    if (sigaction(SIGHUP, &action, NULL) == -1) {
        perror("sigaction SIGHUP");
        return -1;
    }
    if (sigaction(SIGINT, &action, NULL) == -1) {
        perror("sigaction SIGINT");
        return -1;
    }

    return 0;
}

static int setup_socket(void)
{
    int fd;
    int reuse = 1;
    struct sockaddr_in address;

    fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd == -1) {
        perror("socket");
        return -1;
    }

    if (setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &reuse, sizeof(reuse)) == -1) {
        perror("setsockopt");
        close(fd);
        return -1;
    }

    memset(&address, 0, sizeof(address));
    address.sin_family = AF_INET;
    address.sin_addr.s_addr = htonl(INADDR_ANY);
    address.sin_port = htons(PORT);

    if (bind(fd, (struct sockaddr *)&address, sizeof(address)) == -1) {
        perror("bind");
        close(fd);
        return -1;
    }

    if (listen(fd, BACKLOG) == -1) {
        perror("listen");
        close(fd);
        return -1;
    }

    return fd;
}

static void handle_new_connection(int listen_fd, int *client_fd)
{
    int new_fd = accept(listen_fd, NULL, NULL);

    if (new_fd == -1) {
        perror("accept");
        return;
    }

    printf("Новое подключение (fd=%d)\n", new_fd);

    if (new_fd >= FD_SETSIZE) {
        printf("Дескриптор >= FD_SETSIZE, соединение закрыто\n");
        close(new_fd);
        return;
    }

    if (*client_fd == -1) {
        *client_fd = new_fd;
        printf("Соединение оставлено открытым\n");
    } else {
        close(new_fd);
        printf("Лишнее соединение закрыто\n");
    }
}

static void handle_client_data(int *client_fd)
{
    char buffer[BUFFER_SIZE];
    ssize_t received = recv(*client_fd, buffer, sizeof(buffer), 0);

    if (received > 0) {
        printf("Получено байт: %zd\n", received);
    } else if (received == 0) {
        printf("Клиент закрыл соединение\n");
        close(*client_fd);
        *client_fd = -1;
    } else {
        perror("recv");
        close(*client_fd);
        *client_fd = -1;
    }
}

int main(void)
{
    sigset_t wait_mask;
    int listen_fd;
    int client_fd = -1;

    if (setup_signals(&wait_mask) == -1) {
        return EXIT_FAILURE;
    }

    listen_fd = setup_socket();
    if (listen_fd == -1) {
        sigprocmask(SIG_SETMASK, &g_original_mask, NULL);
        return EXIT_FAILURE;
    }

    printf("Сервер запущен на порту %d (PID: %d)\n", PORT, (int)getpid());
    fflush(stdout);

    while (!g_stop_requested) {
        fd_set read_fds;
        int max_fd = listen_fd;
        int ready;

        FD_ZERO(&read_fds);
        FD_SET(listen_fd, &read_fds);

        if (client_fd != -1) {
            FD_SET(client_fd, &read_fds);
            if (client_fd > max_fd) {
                max_fd = client_fd;
            }
        }

        ready = pselect(max_fd + 1, &read_fds, NULL, NULL, NULL, &wait_mask);
        if (ready == -1 && errno != EINTR) {
            perror("pselect");
            break;
        }

        if (g_was_sighup) {
            g_was_sighup = 0;
            printf("Получен сигнал SIGHUP\n");
            fflush(stdout);
        }

        if (g_stop_requested) {
            break;
        }

        if (ready <= 0) {
            continue;
        }

        if (FD_ISSET(listen_fd, &read_fds)) {
            handle_new_connection(listen_fd, &client_fd);
        }

        if (client_fd != -1 && FD_ISSET(client_fd, &read_fds)) {
            handle_client_data(&client_fd);
        }

        fflush(stdout);
    }

    printf("Завершение работы сервера\n");
    if (client_fd != -1) {
        close(client_fd);
    }
    close(listen_fd);
    sigprocmask(SIG_SETMASK, &g_original_mask, NULL);

    return EXIT_SUCCESS;
}
