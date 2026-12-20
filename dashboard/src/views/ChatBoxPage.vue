<script setup>
import Chat from '@/components/chat/Chat.vue'
import { useCustomizerStore } from '@/stores/customizer';
const customizer = useCustomizerStore();
</script>

<template>
    <v-app :theme="customizer.uiTheme" class="haulbot-shell haulbot-chatbox" style="height: 100%; width: 100%;">
        <div class="chatbox-viewport">
            <div id="container">
                <Chat :chatbox-mode="true"></Chat>
            </div>
        </div>
    </v-app>
</template>

<style scoped>
.chatbox-viewport {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    width: 100%;
    height: 100dvh;
    min-height: 0;
}

#container {
    box-sizing: border-box;
    width: calc(100% - 12px);
    height: calc(100dvh - 12px);
    margin: 6px;
    min-height: 0;
}
</style>
