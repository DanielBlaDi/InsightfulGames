package com.prototipo.auth.controller;

import org.junit.jupiter.api.Test;

import javax.sql.DataSource;
import java.sql.Connection;
import java.sql.SQLTransientConnectionException;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class ReadinessControllerTest {

    private final DataSource dataSource = mock(DataSource.class);
    private final ReadinessController controller = new ReadinessController(dataSource);

    @Test
    void readyWhileTheDatabaseAnswersAndReturnsTheConnection() throws Exception {
        Connection connection = mock(Connection.class);
        when(dataSource.getConnection()).thenReturn(connection);
        when(connection.isValid(anyInt())).thenReturn(true, false);

        assertEquals(200, controller.ready().getStatusCode().value());
        assertEquals(503, controller.ready().getStatusCode().value());
        verify(connection, org.mockito.Mockito.times(2)).close();
    }

    @Test
    void notReadyWhenTheDatabaseIsDown() throws Exception {
        when(dataSource.getConnection()).thenThrow(new SQLTransientConnectionException("down"));

        assertEquals(503, controller.ready().getStatusCode().value());
    }
}
