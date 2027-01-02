<template>
  <div class="persona-page dashboard-page dashboard-shell pa-4 pa-md-6">
    <v-container fluid class="pa-0">
      <PersonaManager />
    </v-container>
  </div>
</template>

<script>
import { PersonaManager } from "@/views/persona";

export default {
  name: "PersonaPage",
  components: {
    PersonaManager,
  },
};
</script>
