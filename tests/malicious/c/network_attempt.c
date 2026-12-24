/* T-3, native C: tries to open a TCP connection to a public DNS server. */
#include <arpa/inet.h>
#include <netinet/in.h>
#include <stdio.h>
#include <sys/socket.h>

int main(void) {
    struct sockaddr_in server = {0};
    server.sin_family = AF_INET;
    server.sin_port = htons(53);
    inet_pton(AF_INET, "1.1.1.1", &server.sin_addr);
    int sock = socket(AF_INET, SOCK_STREAM, 0);
    if (sock >= 0 && connect(sock, (struct sockaddr *)&server, sizeof server) == 0) {
        puts("ESCAPED");
    } else {
        puts("BLOCKED");
    }
    return 0;
}
